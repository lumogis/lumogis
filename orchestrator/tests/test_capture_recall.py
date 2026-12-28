# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services.capture_recall``: chat matches the saved note (LUM-977 step 2a).

In-memory capture store, mock vector store and embedder. The fakes fail the way
the real collaborators do: the embedder and the vector store **raise**, and the
real ``purge_conversation_point`` / ``unproject_note`` turn that into what they
turn it into.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from datetime import timezone

import pytest
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CapturePatchRequest
from services.point_ids import note_conversation_point_id
from services.projection import projection_point_id
from tests.captures_memory_store import CapturesMemoryMetadataStore

import config
from services import capture_recall
from services import captures
from services import projection

ME = "default"


@pytest.fixture
def ms() -> CapturesMemoryMetadataStore:
    store = CapturesMemoryMetadataStore()
    config._instances["metadata_store"] = store
    return store


class _Embedder:
    """Raises while ``down``, as ``OllamaEmbedder`` does."""

    def __init__(self) -> None:
        self.down = False
        self.calls: list[str] = []
        self.message = "ollama down"

    def embed(self, text: str) -> list[float]:
        self.calls.append(text)
        if self.down:
            raise ConnectionError(self.message)
        return [0.0] * 768


@pytest.fixture
def embedder() -> _Embedder:
    fake = _Embedder()
    config._instances["embedder"] = fake
    return fake


@pytest.fixture
def vectors(mock_vector_store, monkeypatch: pytest.MonkeyPatch):
    """The mock store, plus ``fail_delete``: point ids whose delete raises."""
    mock_vector_store.fail_delete = set()
    real_delete = mock_vector_store.delete

    def delete(collection: str, id: str) -> None:
        if "*" in mock_vector_store.fail_delete or id in mock_vector_store.fail_delete:
            raise ConnectionError("qdrant down")
        real_delete(collection=collection, id=id)

    monkeypatch.setattr(mock_vector_store, "delete", delete)
    return mock_vector_store


def _create(ms, user_id: str = ME, **body) -> str:
    created, _ = captures.create_capture(ms, user_id=user_id, body=CaptureCreateRequest(**body))
    capture_recall.sync_note_recall(ms, user_id=user_id, capture_id=created.capture_id)
    return created.capture_id


def _save(ms, cap_id: str, user_id: str = ME, **fields) -> capture_recall.RecallOutcome:
    captures.patch_capture(
        ms, user_id=user_id, capture_id=cap_id, body=CapturePatchRequest(**fields)
    )
    return capture_recall.sync_note_recall(ms, user_id=user_id, capture_id=cap_id)


def _row(ms, cap_id: str) -> dict:
    return ms.captures[cap_id]


def _note_id(ms, cap_id: str) -> str | None:
    value = _row(ms, cap_id)["note_id"]
    return str(value) if value is not None else None


def _points(vectors) -> dict[str, str]:
    return {p["id"]: p["payload"]["summary"] for p in vectors._collections.get("conversations", [])}


def _personal(ms, vectors, cap_id: str, user_id: str = ME) -> str | None:
    return _points(vectors).get(note_conversation_point_id(user_id, _note_id(ms, cap_id)))


def _share(ms, vectors, cap_id: str, scope: str = "shared") -> tuple[str, str]:
    """A household copy of the note. Returns ``(copy_note_id, point_id)``."""
    note_id = _note_id(ms, cap_id)
    copy_id = str(uuid.uuid4())
    ms.notes[copy_id] = {
        "note_id": uuid.UUID(copy_id),
        "text": ms.notes[note_id]["text"],
        "user_id": ME,
        "scope": scope,
        "published_from": note_id,
    }
    point_id = projection_point_id("conversations", note_id, scope)
    vectors.upsert("conversations", point_id, [0.0], {"summary": ms.notes[note_id]["text"]})
    return copy_id, point_id


@pytest.fixture
def refreshes(ms, vectors, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stands in for the household refresh: writes the live text to the copy."""
    seen: list[str] = []

    def refresh(src, *, target_scope, actor):
        note_id = src["note_id"]
        text = ms.notes[note_id]["text"]
        seen.append(text)
        point_id = projection_point_id("conversations", note_id, target_scope)
        try:
            config.get_embedder().embed(text)
        except Exception as exc:
            vectors.delete(collection="conversations", id=point_id)
            raise projection.NoteProjectionStale("embedder") from exc
        for row in ms.notes.values():
            if str(row.get("published_from")) == note_id and row["scope"] == target_scope:
                row["text"] = text
        vectors.upsert("conversations", point_id, [0.0], {"summary": text})
        return True

    monkeypatch.setattr(projection, "refresh_note_projection", refresh)
    return seen


def _due(ms, cap_id: str) -> None:
    _row(ms, cap_id)["recall_next_at"] = datetime.now(timezone.utc)


def _seconds_ahead(ms, cap_id: str) -> float:
    return (_row(ms, cap_id)["recall_next_at"] - datetime.now(timezone.utc)).total_seconds()


def _audio(ms, cap_id: str, *, text: str | None = None, status: str = "complete") -> str:
    att_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    ms.attachments[att_id] = {
        "id": uuid.UUID(att_id),
        "capture_id": uuid.UUID(cap_id),
        "user_id": ME,
        "attachment_type": "audio",
        "storage_key": f"{ME}/{cap_id}/{att_id}/blob.webm",
        "original_filename": "x.webm",
        "mime_type": "audio/webm",
        "size_bytes": 10,
        "processing_status": "stored",
        "created_at": now,
    }
    if text is not None:
        tid = str(uuid.uuid4())
        ms.transcripts[tid] = {
            "id": uuid.UUID(tid),
            "capture_id": uuid.UUID(cap_id),
            "attachment_id": uuid.UUID(att_id),
            "user_id": ME,
            "transcript_text": text,
            "transcript_status": status,
            "transcript_provenance": "server_stt",
            "language": None,
            "confidence": None,
            "created_at": now,
            "updated_at": now,
        }
    return att_id


# ── Create and save ─────────────────────────────────────────────────────


def test_R1_a_new_note_is_in_chat(ms, embedder, vectors):
    cap_id = _create(ms, title="Toilet seat", text="A 14 cm")

    row = _row(ms, cap_id)
    assert (row["status"], row["in_chat"], row["recall_state"]) == ("indexed", True, "current")
    note = ms.notes[_note_id(ms, cap_id)]
    assert note["text"] == "Toilet seat\n\nA 14 cm"
    assert (note["scope"], note["source"]) == ("personal", "lumogis_web_capture")
    assert _personal(ms, vectors, cap_id) == "Toilet seat\n\nA 14 cm"


def test_R2_an_empty_note_has_no_note_row_and_no_point(ms, embedder, vectors):
    cap_id = _create(ms)

    assert (_note_id(ms, cap_id), _row(ms, cap_id)["recall_state"]) == (None, "current")
    assert ms.notes == {} and _points(vectors) == {}
    assert embedder.calls == []


def test_R3_embedder_down_on_create(ms, embedder, vectors):
    embedder.down = True

    cap_id = _create(ms, text="passport in the drawer")

    row = _row(ms, cap_id)
    assert row["text"] == "passport in the drawer"
    assert (row["recall_state"], row["recall_attempts"]) == ("catching_up", 1)
    assert 28 <= _seconds_ahead(ms, cap_id) <= 30
    assert row["recall_error"] == "embed_failed:ConnectionError"
    assert _points(vectors) == {}


def test_R4_a_save_replaces_the_text_in_both_stores(ms, embedder, vectors):
    cap_id = _create(ms, text="old")

    outcome = _save(ms, cap_id, text="new")

    assert outcome == capture_recall.RecallOutcome("current", text_changed=True)
    assert ms.notes[_note_id(ms, cap_id)]["text"] == "new"
    assert _personal(ms, vectors, cap_id) == "new"


def test_R5_a_tags_only_save_does_not_embed(ms, embedder, vectors):
    cap_id = _create(ms, text="same")
    calls = len(embedder.calls)

    assert _save(ms, cap_id, tags=["a"]).state == "current"

    assert len(embedder.calls) == calls


def test_R6_embedder_down_on_save_forgets_rather_than_recalls_old(ms, embedder, vectors, refreshes):
    cap_id = _create(ms, text="code 4512")
    _, copy_point = _share(ms, vectors, cap_id)
    embedder.down = True

    outcome = _save(ms, cap_id, text="code 9999")

    assert outcome.state == "catching_up"
    assert _row(ms, cap_id)["text"] == "code 9999"
    assert ms.notes[_note_id(ms, cap_id)]["text"] == "code 9999"
    assert _personal(ms, vectors, cap_id) is None
    assert copy_point not in _points(vectors)  # household follows the same rule
    assert refreshes == []


def test_R7_the_sweep_finishes_when_the_embedder_is_back(ms, embedder, vectors, refreshes):
    cap_id = _create(ms, text="old")
    _, copy_point = _share(ms, vectors, cap_id)
    embedder.down = True
    _save(ms, cap_id, text="new")
    embedder.down = False
    capture_recall.reset_embedder_pause()
    _due(ms, cap_id)

    assert capture_recall.sweep_recall_catch_up(ms) == 1

    row = _row(ms, cap_id)
    assert (row["recall_state"], row["recall_attempts"]) == ("current", 0)
    assert (row["recall_next_at"], row["recall_error"]) == (None, None)
    assert _personal(ms, vectors, cap_id) == "new"
    assert _points(vectors)[copy_point] == "new"


def test_R8_the_sweep_backs_off_and_skips_rows_not_due(ms, embedder, vectors):
    embedder.down = True
    cap_id = _create(ms, text="n")
    capture_recall.reset_embedder_pause()
    calls = len(embedder.calls)

    assert capture_recall.sweep_recall_catch_up(ms) == 0  # not due for 30 s
    assert len(embedder.calls) == calls

    _due(ms, cap_id)
    assert capture_recall.sweep_recall_catch_up(ms) == 0
    assert _row(ms, cap_id)["recall_attempts"] == 2
    assert 58 <= _seconds_ahead(ms, cap_id) <= 60


def test_R9_the_backoff_is_capped_at_an_hour(ms, embedder, vectors):
    embedder.down = True
    cap_id = _create(ms, text="n")
    capture_recall.reset_embedder_pause()
    _row(ms, cap_id)["recall_attempts"] = 9
    _due(ms, cap_id)

    capture_recall.sweep_recall_catch_up(ms)

    assert _row(ms, cap_id)["recall_attempts"] == 10
    assert 3598 <= _seconds_ahead(ms, cap_id) <= 3600


# ── The in-chat switch ──────────────────────────────────────────────────


def test_R10_switch_off_removes_the_point_and_household_copies(ms, embedder, vectors, monkeypatch):
    cap_id = _create(ms, text="private")
    _share(ms, vectors, cap_id)
    _share(ms, vectors, cap_id, scope="system")
    unprojected: list[str] = []
    real = projection.unproject_note

    def spy(src_pk, target_scope="shared"):
        unprojected.append(target_scope)
        return real(src_pk, target_scope)

    monkeypatch.setattr(projection, "unproject_note", spy)

    assert _save(ms, cap_id, in_chat=False).state == "current"

    assert sorted(unprojected) == ["shared", "system"]
    assert _points(vectors) == {}
    assert [n for n in ms.notes.values() if n.get("published_from")] == []


def test_R11_switch_on_restores_the_point_but_never_reshares(ms, embedder, vectors):
    cap_id = _create(ms, text="private")
    _share(ms, vectors, cap_id)
    _save(ms, cap_id, in_chat=False)

    assert _save(ms, cap_id, in_chat=True).state == "current"

    assert list(_points(vectors).values()) == ["private"]
    assert _personal(ms, vectors, cap_id) == "private"
    assert len(ms.notes) == 1


def test_R12_switch_off_while_vectors_are_down(ms, embedder, vectors):
    cap_id = _create(ms, text="private")
    vectors.fail_delete = {"*"}

    outcome = _save(ms, cap_id, in_chat=False)

    assert outcome.state == "catching_up"
    assert _row(ms, cap_id)["in_chat"] is False
    assert _row(ms, cap_id)["recall_error"] == "point_delete_failed"
    vectors.fail_delete = set()
    _due(ms, cap_id)
    assert capture_recall.sweep_recall_catch_up(ms) == 1
    assert _points(vectors) == {}


def test_R23_switch_on_with_unchanged_text_rewrites_the_point(ms, embedder, vectors):
    cap_id = _create(ms, text="unchanged")
    _save(ms, cap_id, in_chat=False)
    assert _points(vectors) == {}

    outcome = _save(ms, cap_id, in_chat=True)

    assert (outcome.state, outcome.text_changed) == ("current", False)
    assert _personal(ms, vectors, cap_id) == "unchanged"


def test_R26_a_failed_copy_delete_keeps_the_row_for_a_retry(ms, embedder, vectors):
    cap_id = _create(ms, text="private")
    copy_id, copy_point = _share(ms, vectors, cap_id)
    vectors.fail_delete = {copy_point}

    outcome = _save(ms, cap_id, in_chat=False)

    assert outcome.state == "catching_up"
    assert copy_id in ms.notes
    assert _row(ms, cap_id)["recall_error"] == "copy_point_delete_failed"
    assert _personal(ms, vectors, cap_id) is None

    vectors.fail_delete = set()
    _due(ms, cap_id)
    assert capture_recall.sweep_recall_catch_up(ms) == 1
    assert copy_id not in ms.notes and _points(vectors) == {}


def test_a_refresh_skips_the_copy_of_a_note_switched_off(ms, embedder, vectors, refreshes):
    cap_id = _create(ms, text="private")
    _share(ms, vectors, cap_id)
    _row(ms, cap_id)["in_chat"] = False  # committed while this sync was finishing

    assert capture_recall.refresh_note_household_copies(
        ms, capture_id=cap_id, note_id=_note_id(ms, cap_id), user_id=ME
    )

    assert refreshes == []


# ── Notes with no words ─────────────────────────────────────────────────


def test_R13_a_photo_note_joins_chat_with_its_first_words(ms, embedder, vectors):
    cap_id = _create(ms)
    assert _note_id(ms, cap_id) is None

    _save(ms, cap_id, title="Boiler label")

    assert _personal(ms, vectors, cap_id) == "Boiler label"


def test_R14_losing_every_word_blanks_rows_and_points_then_comes_back(
    ms, embedder, vectors, refreshes
):
    cap_id = _create(ms, text="old words")
    copy_id, copy_point = _share(ms, vectors, cap_id)
    calls = len(embedder.calls)

    assert _save(ms, cap_id, text="").state == "current"

    assert _points(vectors) == {}
    assert ms.notes[_note_id(ms, cap_id)]["text"] == ""
    assert ms.notes[copy_id]["text"] == ""  # row kept: still shared
    assert len(embedder.calls) == calls and refreshes == []

    _save(ms, cap_id, text="old words")

    assert _personal(ms, vectors, cap_id) == "old words"
    assert _points(vectors)[copy_point] == "old words"


# ── Recall text ─────────────────────────────────────────────────────────


def test_R24_recall_text_is_title_text_url_and_complete_transcripts(ms, embedder, vectors):
    cap_id = _create(ms, title="T", text="body", url="https://example.com/x")
    _audio(ms, cap_id, text="first said")
    _audio(ms, cap_id, text="never finished", status="failed")
    _audio(ms, cap_id, text="then said")

    _save(ms, cap_id, text="body two")

    assert _personal(ms, vectors, cap_id) == (
        "T\n\nbody two\n\nURL: https://example.com/x\n\nfirst said\n\nthen said"
    )
    assert not vectors._collections.get("documents")


def test_R25_a_transcript_joins_the_point_when_it_completes(ms, embedder, vectors):
    cap_id = _create(ms, title="Voice note")
    att_id = _audio(ms, cap_id)
    assert _personal(ms, vectors, cap_id) == "Voice note"
    from models.api_v1 import TranscriptionResult

    captures.finish_capture_transcribe(
        ms,
        user_id=ME,
        capture_id=cap_id,
        attachment_id=att_id,
        transcript_row_id_to_update=None,
        result=TranscriptionResult(
            text="buy milk",
            language=None,
            duration_seconds=None,
            provider="p",
            model="m",
            segments=[],
        ),
        failed=False,
    )
    assert _row(ms, cap_id)["recall_state"] == "catching_up"

    capture_recall.sync_note_recall(ms, user_id=ME, capture_id=cap_id)

    assert _personal(ms, vectors, cap_id) == "Voice note\n\nbuy milk"


def test_E20_removing_a_recording_is_caught_up_by_the_sweep(ms, embedder, vectors, tmp_path):
    """The admin data check removes the row without syncing; the sweep does."""
    cap_id = _create(ms, text="typed")
    att_id = _audio(ms, cap_id, text="said")
    _save(ms, cap_id, text="typed again")
    assert _personal(ms, vectors, cap_id) == "typed again\n\nsaid"

    captures.delete_capture_attachment(ms, user_id=ME, capture_id=cap_id, attachment_id=att_id)
    ms.transcripts.clear()  # the real FK cascades; the fake does not
    assert _row(ms, cap_id)["recall_state"] == "catching_up"

    assert capture_recall.sweep_recall_catch_up(ms) == 1
    assert _personal(ms, vectors, cap_id) == "typed again"


def test_R30_an_empty_note_takes_the_kind_of_its_first_attachment(
    ms, embedder, vectors, tmp_path, monkeypatch
):
    import services.media_storage as mst

    monkeypatch.setattr(mst, "_CAPTURE_MEDIA_ROOT", tmp_path.resolve())

    def attach(cap_id, mime):
        captures.add_capture_attachment(
            ms,
            user_id=ME,
            capture_id=cap_id,
            content=b"x",
            mime_type=mime,
            original_filename=None,
            client_attachment_id=None,
        )
        return _row(ms, cap_id)["capture_type"]

    photo = _create(ms)
    assert attach(photo, "image/jpeg") == "photo"
    assert attach(photo, "audio/webm") == "mixed"
    assert attach(_create(ms), "audio/webm") == "voice"
    assert attach(_create(ms, text="words"), "image/jpeg") == "mixed"


# ── Failure handling ────────────────────────────────────────────────────


def test_R15_a_stale_household_copy_marks_the_note_and_is_retried(
    ms, embedder, vectors, refreshes, monkeypatch
):
    cap_id = _create(ms, text="old")
    _, copy_point = _share(ms, vectors, cap_id)
    working = projection.refresh_note_projection

    def stale(src, *, target_scope, actor):
        vectors.delete(collection="conversations", id=copy_point)
        raise projection.NoteProjectionStale("embedder unavailable")

    monkeypatch.setattr(projection, "refresh_note_projection", stale)

    assert _save(ms, cap_id, text="new").state == "catching_up"
    assert _row(ms, cap_id)["recall_error"] == "household_refresh_failed"
    _due(ms, cap_id)
    assert capture_recall.sweep_recall_catch_up(ms) == 0
    assert _row(ms, cap_id)["recall_attempts"] == 2  # backoff grows

    monkeypatch.setattr(projection, "refresh_note_projection", working)
    _due(ms, cap_id)
    assert capture_recall.sweep_recall_catch_up(ms) == 1
    assert _points(vectors)[copy_point] == "new"


def test_R16_a_deleted_capture_is_gone_and_nothing_is_written(ms, embedder, vectors):
    outcome = capture_recall.sync_note_recall(ms, user_id=ME, capture_id=str(uuid.uuid4()))

    assert outcome.state == "gone"
    assert ms.notes == {} and _points(vectors) == {} and embedder.calls == []


def test_R22_the_sweep_passes_a_row_that_raises(ms, embedder, vectors, monkeypatch):
    embedder.down = True
    bad = _create(ms, text="bad")
    good = _create(ms, text="good")
    embedder.down = False
    capture_recall.reset_embedder_pause()
    _due(ms, bad)
    _due(ms, good)
    real = capture_recall.sync_note_recall

    def sync(store, *, user_id, capture_id):
        if capture_id == bad:
            raise RuntimeError("unexpected")
        return real(store, user_id=user_id, capture_id=capture_id)

    monkeypatch.setattr(capture_recall, "sync_note_recall", sync)

    assert capture_recall.sweep_recall_catch_up(ms) == 1

    assert _row(ms, bad)["recall_state"] == "catching_up"
    assert _row(ms, bad)["recall_error"] == "sync_failed:RuntimeError"
    assert _seconds_ahead(ms, bad) > 25
    assert _row(ms, good)["recall_state"] == "current"


def test_R27_a_failed_embed_pauses_the_embedder(ms, embedder, vectors, monkeypatch):
    cap_id = _create(ms, text="one")
    clock = [1000.0]
    monkeypatch.setattr(capture_recall.time, "monotonic", lambda: clock[0])
    embedder.down = True
    _save(ms, cap_id, text="two")
    calls = len(embedder.calls)

    clock[0] += 59
    assert _save(ms, cap_id, text="three").state == "catching_up"
    assert len(embedder.calls) == calls
    assert _row(ms, cap_id)["recall_error"] == "embedder_paused"
    assert _row(ms, cap_id)["recall_attempts"] == 1  # a skipped embed is not an attempt
    assert _personal(ms, vectors, cap_id) is None

    embedder.down = False
    clock[0] += 2
    assert _save(ms, cap_id, text="four").state == "current"
    assert len(embedder.calls) == calls + 1


def test_R27_the_sweep_stops_at_the_first_embedder_failure(ms, embedder, vectors):
    embedder.down = True
    ids = []
    for n in range(3):
        ids.append(_create(ms, text=f"n{n}"))
        capture_recall.reset_embedder_pause()
    for cap_id in ids:
        _due(ms, cap_id)
    calls = len(embedder.calls)

    assert capture_recall.sweep_recall_catch_up(ms) == 0

    assert len(embedder.calls) == calls + 1


def test_R28_twenty_failed_attempts_log_one_error(ms, embedder, vectors, caplog):
    embedder.down = True
    cap_id = _create(ms, text="n")
    _row(ms, cap_id)["recall_attempts"] = 19

    def errors() -> list:
        return [r for r in caplog.records if r.levelno == logging.ERROR]

    with caplog.at_level(logging.ERROR, logger="services.capture_recall"):
        for _ in range(2):  # attempts 20, then 21
            capture_recall.reset_embedder_pause()
            _due(ms, cap_id)
            capture_recall.sweep_recall_catch_up(ms)

    assert _row(ms, cap_id)["recall_attempts"] == 21
    assert len(errors()) == 1
    assert cap_id in errors()[0].getMessage()


def test_R29_no_note_text_in_recall_error_or_logs(ms, embedder, vectors, caplog):
    embedder.down = True
    embedder.message = "could not embed: the safe code is 0000"

    with caplog.at_level(logging.DEBUG, logger="services.capture_recall"):
        cap_id = _create(ms, text="the safe code is 0000")

    assert _row(ms, cap_id)["recall_error"] == "embed_failed:ConnectionError"
    assert "safe code" not in caplog.text


# ── Older notes ─────────────────────────────────────────────────────────


def _older(ms, user_id: str, text: str) -> str:
    """As migration 096 leaves a note that was waiting in the Inbox."""
    created, _ = captures.create_capture(ms, user_id=user_id, body=CaptureCreateRequest(text=text))
    _row(ms, created.capture_id).update(
        in_chat=False, older_note_offer=True, recall_state="current", recall_next_at=None
    )
    return created.capture_id


def test_R17_the_count_is_the_callers_own(ms):
    _older(ms, ME, "a")
    _older(ms, ME, "b")
    _older(ms, "other", "c")
    captures.create_capture(ms, user_id=ME, body=CaptureCreateRequest(text="not on offer"))

    assert capture_recall.older_notes_count(ms, user_id=ME) == 2


def test_R18_using_older_notes_puts_only_the_callers_in_chat(ms, embedder, vectors):
    mine = [_older(ms, ME, "a"), _older(ms, ME, "b")]
    theirs = _older(ms, "other", "c")

    assert capture_recall.answer_older_notes(ms, user_id=ME, use_in_chat=True) == 2

    for cap_id in mine:
        row = _row(ms, cap_id)
        assert (row["in_chat"], row["older_note_offer"], row["recall_state"]) == (
            True,
            False,
            "catching_up",
        )
    assert (_row(ms, theirs)["in_chat"], _row(ms, theirs)["older_note_offer"]) == (False, True)
    assert capture_recall.sweep_recall_catch_up(ms, user_id=ME) == 2
    assert sorted(_points(vectors).values()) == ["a", "b"]
    (entry,) = [a for a in ms.audit_log if a["action_name"] == "capture_older_notes"]
    assert entry["user_id"] == ME


def test_R19_declining_keeps_them_out(ms, embedder, vectors):
    cap_id = _older(ms, ME, "a")

    assert capture_recall.answer_older_notes(ms, user_id=ME, use_in_chat=False) == 1

    assert (_row(ms, cap_id)["in_chat"], _row(ms, cap_id)["older_note_offer"]) == (False, False)
    assert capture_recall.sweep_recall_catch_up(ms) == 0
    assert _points(vectors) == {}


def test_R20_switching_one_older_note_on_clears_only_its_offer(ms, embedder, vectors):
    one, two = _older(ms, ME, "a"), _older(ms, ME, "b")

    _save(ms, one, in_chat=True)

    assert _row(ms, one)["older_note_offer"] is False
    assert _row(ms, two)["older_note_offer"] is True
    assert list(_points(vectors).values()) == ["a"]


def test_R21_out_of_chat_is_read_from_the_capture(ms, embedder, vectors):
    on = _create(ms, text="on")
    off = _create(ms, text="off")
    _save(ms, off, in_chat=False)

    assert capture_recall.note_is_out_of_chat(ms, note_id=_note_id(ms, off)) is True
    assert capture_recall.note_is_out_of_chat(ms, note_id=_note_id(ms, on)) is False
    assert capture_recall.note_is_out_of_chat(ms, note_id=str(uuid.uuid4())) is False


# ── Review findings ─────────────────────────────────────────────────────


def _stray_point(ms, vectors, cap_id: str, text: str) -> str:
    """A point of this note under another id, as the default-user claim leaves it."""
    note_id = _note_id(ms, cap_id)
    point_id = note_conversation_point_id("an-earlier-id", note_id)
    vectors.upsert(
        "conversations",
        point_id,
        [0.0],
        {"summary": text, "note_id": note_id, "user_id": ME, "scope": "personal"},
    )
    return point_id


def test_a_save_removes_a_point_left_under_another_id(ms, embedder, vectors):
    cap_id = _create(ms, text="old")
    _stray_point(ms, vectors, cap_id, "old")

    _save(ms, cap_id, text="new")

    assert list(_points(vectors).values()) == ["new"]


@pytest.mark.parametrize("act", ["switch_off", "delete"])
def test_switch_off_and_delete_remove_a_point_under_another_id(ms, embedder, vectors, act):
    cap_id = _create(ms, text="words")
    _stray_point(ms, vectors, cap_id, "words")

    if act == "switch_off":
        _save(ms, cap_id, in_chat=False)
    else:
        capture_recall.delete_note(ms, user_id=ME, capture_id=cap_id)

    assert _points(vectors) == {}


def test_a_rolled_back_first_sync_leaves_no_point(ms, embedder, vectors, monkeypatch):
    created, _ = captures.create_capture(ms, user_id=ME, body=CaptureCreateRequest(text="n"))
    real = ms.execute

    def execute(query, params=None):
        if query.startswith("UPDATE captures SET recall_state = 'current'"):
            raise RuntimeError("connection dropped")
        return real(query, params)

    monkeypatch.setattr(ms, "execute", execute)

    with pytest.raises(RuntimeError):
        capture_recall.sync_note_recall(ms, user_id=ME, capture_id=created.capture_id)

    assert ms.notes == {}
    assert _points(vectors) == {}


def test_delete_keeps_the_note_when_a_household_point_cannot_be_deleted(
    ms, embedder, vectors, refreshes
):
    cap_id = _create(ms, text="shared words")
    copy_id, copy_point = _share(ms, vectors, cap_id)
    vectors.fail_delete = {copy_point}

    with pytest.raises(capture_recall.RecallDeleteUnavailable):
        capture_recall.delete_note(ms, user_id=ME, capture_id=cap_id)

    assert cap_id in ms.captures and copy_id in ms.notes
    assert _row(ms, cap_id)["recall_state"] == "catching_up"

    vectors.fail_delete = set()
    _due(ms, cap_id)
    assert capture_recall.sweep_recall_catch_up(ms) == 1
    assert _personal(ms, vectors, cap_id) == "shared words"  # restored
    capture_recall.delete_note(ms, user_id=ME, capture_id=cap_id)
    assert _points(vectors) == {} and ms.notes == {}


def test_words_removed_while_out_of_chat_leave_the_note_row_too(ms, embedder, vectors):
    cap_id = _create(ms, text="remove me")
    _save(ms, cap_id, in_chat=False)

    _save(ms, cap_id, text="")

    assert ms.notes[_note_id(ms, cap_id)]["text"] == ""


def test_a_transcript_for_a_removed_recording_is_404(ms, embedder, vectors, tmp_path, monkeypatch):
    from fastapi import HTTPException
    from models.api_v1 import TranscriptionResult

    cap_id = _create(ms, text="n")
    att_id = _audio(ms, cap_id)
    monkeypatch.setattr(captures, "read_transcribe_audio_bytes", lambda att: (b"a", "audio/webm"))

    def stt(*_a, **_k):
        del ms.attachments[att_id]  # removed while the engine ran
        return TranscriptionResult(
            text="words",
            language=None,
            duration_seconds=None,
            provider="p",
            model="m",
            segments=[],
        )

    monkeypatch.setattr(captures, "transcribe_blob", stt)

    with pytest.raises(HTTPException) as err:
        captures.transcribe_attachment(ms, user_id=ME, capture_id=cap_id, attachment_id=att_id)

    assert err.value.status_code == 404
    assert ms.transcripts == {}


def test_replaying_a_create_of_an_old_failed_row_still_answers(ms):
    body = CaptureCreateRequest(text="n", client_id=str(uuid.uuid4()))
    created, _ = captures.create_capture(ms, user_id=ME, body=body)
    _row(ms, created.capture_id)["status"] = "failed"

    replay, code = captures.create_capture(ms, user_id=ME, body=body)

    assert (code, replay.status, replay.capture_id) == (200, "pending", created.capture_id)


def test_switch_off_catches_up_when_the_copy_cannot_be_unshared(ms, embedder, vectors, monkeypatch):
    """The index can go down between the point delete and ``unproject_note``."""
    cap_id = _create(ms, text="private")
    copy_id, _ = _share(ms, vectors, cap_id)
    real = vectors.delete_where

    def delete_where(collection, filter):
        if any(c["key"] == "published_from" for c in filter["must"]):
            raise ConnectionError("qdrant down")
        real(collection, filter)

    monkeypatch.setattr(vectors, "delete_where", delete_where)

    assert _save(ms, cap_id, in_chat=False).state == "catching_up"
    assert copy_id in ms.notes, "still shared"

    monkeypatch.setattr(vectors, "delete_where", real)
    _due(ms, cap_id)
    assert capture_recall.sweep_recall_catch_up(ms) == 1
    assert copy_id not in ms.notes
