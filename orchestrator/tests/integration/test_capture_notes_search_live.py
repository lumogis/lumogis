# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Notes order, search and the edit time on a real Postgres (LUM-977 step 3).

Only Postgres can prove these: the ``ILIKE`` arms and their escaping, the list
order, and migration 097's trigger.

Skips without a backend on a laptop; fails under
``scripts/test-env.sh run --tier 2`` (``LUMOGIS_REQUIRE_INTEGRATION_DB=1``).
"""

from __future__ import annotations

import statistics
import time
import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CapturePatchRequest

from services import captures
from services import media_storage

_MIG = Path(__file__).resolve().parents[3] / "postgres/migrations/097-capture-pin-and-ticks.sql"
_PAST = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

#: ``(name, before, after, is_tick_only)``. The same six cases are ``TICK_CASES``
#: in ``clients/lumogis-web/tests/features/capture/noteChecklist.test.ts``.
TICK_CASES = [
    ("tick", "- [ ] a\n- [ ] b", "- [ ] a\n- [x] b", True),
    ("untick", "- [x] a\n- [ ] b", "- [ ] a\n- [ ] b", True),
    ("capital X", "- [ ] a\n- [ ] b", "- [X] a\n- [ ] b", True),
    ("tick and a word", "- [ ] a\n- [ ] b", "- [x] a\n- [ ] c", False),
    ("reorder", "- [ ] a\n- [ ] b", "- [ ] b\n- [ ] a", False),
    ("not at a line start", "text - [ ] a", "text - [x] a", False),
]


@pytest.fixture
def notes(live_stores, monkeypatch, tmp_path):
    """Two members over real Postgres; their rows are removed afterwards."""
    ms, _ = live_stores
    ms.execute(_MIG.read_text())  # a replay on a migrated database must be a no-op
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path.resolve())
    suffix = uuid.uuid4().hex[:8]
    alice, bob = f"lum977s-alice-{suffix}", f"lum977s-bob-{suffix}"
    try:
        yield SimpleNamespace(ms=ms, alice=alice, bob=bob)
    finally:
        ms.execute("DELETE FROM captures WHERE user_id = ANY(%s)", ([alice, bob],))


def _create(h, text: str | None = None, *, user: str | None = None, **fields) -> str:
    created, _ = captures.create_capture(
        h.ms, user_id=user or h.alice, body=CaptureCreateRequest(text=text, **fields)
    )
    return created.capture_id


def _patch(h, cap_id: str, **fields) -> None:
    captures.patch_capture(
        h.ms, user_id=h.alice, capture_id=cap_id, body=CapturePatchRequest(**fields)
    )


def _list(h, *, q=None, limit=100, offset=0):
    return captures.list_captures(
        h.ms, user_id=h.alice, scope=None, limit=limit, offset=offset, q=q
    )


def _ids(h, q=None) -> list[str]:
    return [item.id for item in _list(h, q=q)[0]]


def _edited_at(h, cap_id: str) -> datetime:
    row = h.ms.fetch_one("SELECT updated_at FROM captures WHERE id = %s::uuid", (cap_id,))
    return row["updated_at"]


def _transcript(h, cap_id: str, text: str, *, status="complete", user: str | None = None) -> None:
    user = user or h.alice
    att_id = str(uuid.uuid4())
    h.ms.execute(
        "INSERT INTO capture_attachments (id, capture_id, user_id, attachment_type, "
        "storage_key, mime_type, size_bytes) VALUES (%s, %s, %s, 'audio', %s, 'audio/webm', 1)",
        (att_id, cap_id, user, f"{user}/{cap_id}/{att_id}/blob.webm"),
    )
    h.ms.execute(
        "INSERT INTO capture_transcripts (capture_id, attachment_id, user_id, "
        "transcript_status, transcript_text, transcript_provenance) "
        "VALUES (%s, %s, %s, %s, %s, 'server_stt')",
        (cap_id, att_id, user, status, text),
    )


def test_L1_order_is_pinned_then_newest_edit(notes):
    a, b, c = _create(notes, "a"), _create(notes, "b"), _create(notes, "c")
    _patch(notes, b, pinned=True)
    _patch(notes, a, text="a edited")
    _patch(notes, c, text="c edited")
    assert _ids(notes) == [b, c, a]


def test_L2_L14_pin_and_in_chat_do_not_move_the_edit_time(notes):
    a, b = _create(notes, "a"), _create(notes, "b")
    before = _edited_at(notes, a)
    _patch(notes, a, pinned=True)
    assert _ids(notes) == [a, b]
    _patch(notes, a, pinned=False)
    _patch(notes, a, in_chat=False)
    assert _edited_at(notes, a) == before
    assert _ids(notes) == [b, a]


def test_L3_a_tick_does_not_reorder(notes):
    old = _create(notes, "- [ ] milk")
    new = _create(notes, "newer")
    _patch(notes, old, text="- [x] milk")
    assert _ids(notes) == [new, old]
    assert [i.text for i in _list(notes)[0]] == ["newer", "- [x] milk"]


def test_L4_part_of_a_word_in_any_case(notes):
    hit = _create(notes, "Buy oat milk")
    _create(notes, "Buy bread")
    assert _ids(notes, q="mil") == [hit]
    assert _ids(notes, q="MILK") == [hit]


def test_L5_title_url_and_complete_transcripts_are_searched(notes):
    titled = _create(notes, "x", title="Zanzibar trip")
    linked = _create(notes, url="https://example.org/quokka")
    spoken = _create(notes, "voice one")
    _transcript(notes, spoken, "remember the marmalade")
    unfinished = _create(notes, "voice two")
    _transcript(notes, unfinished, "remember the periwinkle", status="processing")

    assert _ids(notes, q="zanzi") == [titled]
    assert _ids(notes, q="quokka") == [linked]
    assert _ids(notes, q="marmal") == [spoken]
    assert _ids(notes, q="periwink") == []


def test_L6_wildcards_and_backslashes_match_literally(notes):
    percent = _create(notes, "100% sure")
    _create(notes, "100 sure")
    under = _create(notes, "a_b")
    _create(notes, "axb")
    slash = _create(notes, "C:\\temp")

    assert _ids(notes, q="100%") == [percent]
    assert _ids(notes, q="a_b") == [under]
    assert _ids(notes, q="\\t") == [slash]
    assert _ids(notes, q="\\x") == []


def test_L7_another_members_notes_and_transcripts_never_match(notes):
    _create(notes, "bob's pelican", user=notes.bob)
    bobs = _create(notes, "voice", user=notes.bob)
    _transcript(notes, bobs, "pelican again", user=notes.bob)
    # A transcript row of bob's hung on alice's note must not match for alice either.
    mine = _create(notes, "voice of mine")
    _transcript(notes, mine, "stray pelican", user=notes.bob)

    items, total = _list(notes, q="pelican")
    assert (items, total) == ([], 0)


def test_L8_paging_and_count_with_a_query(notes):
    made = {_create(notes, f"walrus {n}") for n in range(35)}
    _create(notes, "unrelated")

    first, total = _list(notes, q="walrus", limit=30)
    second, total_again = _list(notes, q="walrus", limit=30, offset=30)

    assert (total, total_again) == (35, 35)
    assert (len(first), len(second)) == (30, 5)
    assert {i.id for i in first + second} == made


def test_L9_replaying_097_leaves_existing_rows_alone(notes):
    row = notes.ms.fetch_one(
        "INSERT INTO captures (user_id, status, text, updated_at) "
        "VALUES (%s, 'indexed', '- [x] old', %s) RETURNING id",
        (notes.alice, _PAST),
    )
    notes.ms.execute(_MIG.read_text())
    after = notes.ms.fetch_one(
        "SELECT updated_at, pinned_at FROM captures WHERE id = %s", (row["id"],)
    )
    assert (after["updated_at"], after["pinned_at"]) == (_PAST, None)


def test_M2_M3_the_column_trigger_and_index_exist(notes):
    column = notes.ms.fetch_one(
        "SELECT data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'captures' AND column_name = 'pinned_at'"
    )
    assert (column["data_type"], column["is_nullable"]) == ("timestamp with time zone", "YES")
    trigger = notes.ms.fetch_one(
        "SELECT pg_get_triggerdef(oid) AS d FROM pg_trigger "
        "WHERE tgname = 'set_captures_updated_at'"
    )
    assert "regexp_replace" in trigger["d"]
    assert notes.ms.fetch_one(
        "SELECT 1 AS x FROM pg_indexes WHERE indexname = 'captures_user_pinned_updated_idx'"
    )


def test_L10_search_time_is_logged(notes):
    notes.ms.execute(
        "INSERT INTO captures (user_id, status, title, text) "
        "SELECT %s, 'indexed', 'note ' || n, repeat('lorem ipsum dolor sit amet ', 20) || n "
        "FROM generate_series(1, 5000) AS n",
        (notes.alice,),
    )
    notes.ms.execute("ANALYZE captures")
    timings = []
    for _ in range(20):
        started = time.perf_counter()
        assert _list(notes, q="zzq", limit=30)[1] == 0
        timings.append((time.perf_counter() - started) * 1000)
    p95 = statistics.quantiles(timings, n=20)[-1]
    print(f"\nL10 notes search over 5000 notes: p95 {p95:.1f} ms")  # noqa: T201


def test_L11_order_with_a_query(notes):
    a, b, c = _create(notes, "otter a"), _create(notes, "otter b"), _create(notes, "otter c")
    _create(notes, "no match")
    _patch(notes, a, pinned=True)
    _patch(notes, b, text="otter b edited")

    items, total = _list(notes, q="otter")

    assert [i.id for i in items] == [a, b, c]
    assert [i.pinned for i in items] == [True, False, False]
    assert total == 3


@pytest.mark.parametrize(
    "before,after,tick_only", [c[1:] for c in TICK_CASES], ids=[c[0] for c in TICK_CASES]
)
def test_L12_the_trigger_ignores_ticks_only(notes, before, after, tick_only):
    cap_id = _create(notes, before)
    stamped = _edited_at(notes, cap_id)
    _patch(notes, cap_id, text=after)
    assert (_edited_at(notes, cap_id) == stamped) is tick_only


@pytest.mark.parametrize(
    "fields", [{"text": "- [ ] a\n- [ ] new"}, {"title": "Shopping"}], ids=["new item", "title"]
)
def test_L12_a_new_item_or_title_is_an_edit(notes, fields):
    cap_id = _create(notes, "- [ ] a")
    stamped = _edited_at(notes, cap_id)
    _patch(notes, cap_id, **fields)
    assert _edited_at(notes, cap_id) > stamped


def test_L13_adding_and_deleting_an_attachment_are_edits(notes):
    cap_id = _create(notes, "words")
    created = _edited_at(notes, cap_id)
    attachment, status = captures.add_capture_attachment(
        notes.ms,
        user_id=notes.alice,
        capture_id=cap_id,
        content=b"bytes",
        mime_type="image/jpeg",
        original_filename="a.jpg",
        client_attachment_id=None,
    )
    assert status == 201
    added = _edited_at(notes, cap_id)
    assert added > created

    captures.delete_capture_attachment(
        notes.ms, user_id=notes.alice, capture_id=cap_id, attachment_id=attachment.id
    )
    assert _edited_at(notes, cap_id) > added


def test_pin_tick_and_chat_switch_leave_a_note_with_a_photo_in_place(notes):
    cap_id = _create(notes, "- [ ] milk")
    captures.add_capture_attachment(
        notes.ms,
        user_id=notes.alice,
        capture_id=cap_id,
        content=b"bytes",
        mime_type="image/jpeg",
        original_filename="a.jpg",
        client_attachment_id=None,
    )
    stamped = _edited_at(notes, cap_id)

    _patch(notes, cap_id, pinned=True)
    _patch(notes, cap_id, in_chat=False)
    _patch(notes, cap_id, text="- [x] milk")

    assert _edited_at(notes, cap_id) == stamped
    assert captures.get_capture(notes.ms, user_id=notes.alice, capture_id=cap_id).capture_type == (
        "mixed"
    )
