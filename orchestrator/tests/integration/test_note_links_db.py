# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: E501, E741 - SQL and one-line scenario tests
"""Links saved in notes, on a real Postgres + Qdrant (LUM-1102) — the **[db]** tests.

Everything whose answer depends on Postgres semantics lives here: the reconcile
(``ON CONFLICT``, the deferred position constraint, ``FOR UPDATE``), the CHECKs, the
queue (``enqueue_or_delay``, FIFO), the dead-job rule, the notes search. ``link_reader.read``
is the one seam stubbed (no internet); the production writers and readers run as the
routes and the batch handler call them.

Skips without a backend on a laptop; fails under ``scripts/test-env.sh run --tier 2``.
"""

from __future__ import annotations

import functools
import logging
import statistics
import time
import uuid
from datetime import date
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from types import SimpleNamespace

import httpx
import psycopg2
import psycopg2.errors
import pytest
from fastapi import HTTPException
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CapturePatchRequest
from services.batch_handlers import note_links as handler_mod
from services.link_reader import LinkReadResult
from services.outbound_signal_fetch import fetch_page
from services.point_ids import note_link_point_id
from tests._httpx_streams import streamed_response

import config
from services import batch_queue
from services import capture_recall
from services import captures
from services import link_reader
from services import memory
from services import note_links
from services import outbound_http_url

CONV = "conversations"
_REAL_READ = link_reader.read
_DIM = 768

ARTICLE = LinkReadResult(
    state="read",
    reason=None,
    title="Heat pumps explained",
    site="Home Energy Journal",
    published=date(2025, 3, 4),
    text="A heat pump moves heat. The refrigerant loop carries it. " * 20,
)


def _not_read(reason: str) -> LinkReadResult:
    return LinkReadResult(state="not_read", reason=reason)  # type: ignore[arg-type]


@pytest.fixture
def h(live_stores, monkeypatch):
    """Two members over real Postgres + Qdrant at "Local AI + online lookups"."""
    ms, vs = live_stores
    vs.create_collection(CONV, _DIM)
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: None)
    capture_recall.reset_embedder_pause()
    monkeypatch.setattr(
        note_links,
        "_read_limiter",
        note_links.RequestRateLimiter(max_requests=20, window_seconds=600),
    )
    suffix = uuid.uuid4().hex[:8]
    users = {}
    for name in ("alice", "bob"):
        uid = f"lum1102-{name}-{suffix}"
        ms.execute(
            "INSERT INTO users (id, email, password_hash, role, disabled, allows_shared) "
            "VALUES (%s, %s, 'x', 'user', FALSE, TRUE)",
            (uid, f"{uid}@home.lan"),
        )
        users[name] = uid
    ms.execute(
        "INSERT INTO app_settings (key, value) VALUES ('privacy_mode', 'allow_lookups') "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
    )
    reads: dict[str, LinkReadResult] = {}
    calls: list[str] = []

    def fake_read(url: str, *, stop_at=None) -> LinkReadResult:
        calls.append(url)
        return reads.get(url, ARTICLE)

    monkeypatch.setattr(link_reader, "read", fake_read)
    ms.execute("DELETE FROM user_batch_jobs WHERE kind = 'note_links'")
    ns = SimpleNamespace(ms=ms, vs=vs, a=users["alice"], b=users["bob"], reads=reads, calls=calls)
    try:
        yield ns
    finally:
        ids = list(users.values())
        for sql in (
            "DELETE FROM captures WHERE user_id = ANY(%s)",
            "DELETE FROM notes WHERE user_id = ANY(%s)",
            "DELETE FROM audit_log WHERE user_id = ANY(%s)",
            "DELETE FROM user_batch_jobs WHERE user_id = ANY(%s)",
            "DELETE FROM users WHERE id = ANY(%s)",
        ):
            ms.execute(sql, (ids,))
        ms.execute("DELETE FROM app_settings WHERE key = 'privacy_mode'")
        for uid in ids:
            vs.delete_where(CONV, {"must": [{"key": "user_id", "match": {"value": uid}}]})


def _level(h, level: str) -> None:
    h.ms.execute("UPDATE app_settings SET value = %s WHERE key = 'privacy_mode'", (level,))


def _save(h, text, *, user=None, url=None) -> str:
    """Create a note as the route does: save, sync recall, schedule the link read."""
    user = user or h.a
    created, _ = captures.create_capture(
        h.ms, user_id=user, body=CaptureCreateRequest(text=text, url=url)
    )
    capture_recall.sync_note_recall(h.ms, user_id=user, capture_id=created.capture_id)
    note_links.schedule_link_read(h.ms, user_id=user, capture_id=created.capture_id)
    return created.capture_id


def _edit(h, cap, *, user=None, **fields) -> None:
    user = user or h.a
    captures.patch_capture(h.ms, user_id=user, capture_id=cap, body=CapturePatchRequest(**fields))
    capture_recall.sync_note_recall(h.ms, user_id=user, capture_id=cap)
    note_links.schedule_link_read(h.ms, user_id=user, capture_id=cap)


def _job(h, cap, *, user=None) -> None:
    """One run of the batch handler, as the worker would run it."""
    handler_mod.handle(
        user_id=user or h.a, payload=handler_mod.NoteLinksPayload(capture_id=cap), job_id=1
    )


def _rows(h, cap) -> list[dict]:
    return h.ms.fetch_all(
        "SELECT * FROM capture_links WHERE capture_id = %s::uuid ORDER BY position", (cap,)
    )


def _pending(h, cap=None) -> list[dict]:
    return h.ms.fetch_all(
        "SELECT * FROM user_batch_jobs WHERE kind = 'note_links' AND status = 'pending' "
        "AND (%s::text IS NULL OR payload->>'capture_id' = %s::text) ORDER BY id",
        (cap, cap),
    )


def _points(h, cap) -> list[dict]:
    return [
        p
        for p in h.vs.scroll_collection(CONV)
        if (p.get("payload") or {}).get("link_capture") == cap
    ]


def _detail(h, cap, user=None):
    return captures.get_capture(h.ms, user_id=user or h.a, capture_id=cap)


L1, L2, L3 = "https://example.org/one", "https://example.org/two", "https://example.org/three"


# ── scheduling ────────────────────────────────────────────────────────


def test_first_links_get_rows_at_save_time(h):
    cap = _save(h, f"read {L1} and {L2}")
    assert [(r["url"], r["state"]) for r in _rows(h, cap)] == [(L1, "waiting"), (L2, "waiting")]
    assert len(_pending(h, cap)) == 1
    assert h.calls == []  # nothing fetched on the save path

    _level(h, "local_only")
    cap2 = _save(h, f"read {L1}")
    assert [(r["state"], r["reason"]) for r in _rows(h, cap2)] == [("not_read", "privacy_level")]
    assert _pending(h, cap2) == []  # no job at Local only

    _level(h, "allow_lookups")
    cap3 = _save(h, "see https://example.org/reset?token=abc")
    assert [(r["state"], r["reason"]) for r in _rows(h, cap3)] == [("not_read", "private_link")]
    assert _pending(h, cap3) == []


def test_schedule_does_nothing_when_links_unchanged(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    h.ms.execute("DELETE FROM user_batch_jobs WHERE kind = 'note_links'")
    note_links.schedule_link_read(h.ms, user_id=h.a, capture_id=cap)
    assert _pending(h, cap) == []


def test_schedule_enqueues_on_new_link_and_pushes_back_a_pending_job(h):
    cap = _save(h, f"read {L1}")
    first = _pending(h, cap)
    assert len(first) == 1
    h.ms.execute("UPDATE user_batch_jobs SET run_after = now() WHERE id = %s", (first[0]["id"],))
    _edit(h, cap, text=f"read {L1} and {L2}")
    after = _pending(h, cap)
    assert len(after) == 1 and after[0]["id"] == first[0]["id"]
    assert after[0]["run_after"] > datetime.now(timezone.utc) + timedelta(seconds=10)


def test_enqueue_or_delay_leaves_a_backing_off_job_alone(h):
    cap = _save(h, f"read {L1}")
    job = _pending(h, cap)[0]
    h.ms.execute(
        "UPDATE user_batch_jobs SET attempt = 1, run_after = now() + interval '2 minutes' "
        "WHERE id = %s",
        (job["id"],),
    )
    before = _pending(h, cap)[0]["run_after"]
    _edit(h, cap, text=f"read {L1} and {L2}")
    jobs = _pending(h, cap)
    assert len(jobs) == 2
    assert next(j for j in jobs if j["id"] == job["id"])["run_after"] == before


def test_enqueue_or_delay_rejects_unknown_match_key(h):
    import services.batch_handlers  # noqa: F401

    with pytest.raises(ValueError):
        batch_queue.enqueue_or_delay(
            user_id=h.a,
            kind="note_links",
            payload={"capture_id": str(uuid.uuid4())},
            match_key="url; DROP TABLE x",
            run_after=datetime.now(timezone.utc),
        )


def test_off_switch_schedules_and_reads_nothing(h, monkeypatch):
    monkeypatch.setenv("LUMOGIS_NOTE_LINK_READS", "false")
    cap = _save(h, f"read {L1}")
    assert _rows(h, cap) == [] and _pending(h, cap) == []
    monkeypatch.setenv("LUMOGIS_NOTE_LINK_READS", "true")
    cap2 = _save(h, f"read {L1}")
    monkeypatch.setenv("LUMOGIS_NOTE_LINK_READS", "false")
    _job(h, cap2)
    assert h.calls == []
    assert (
        note_links.request_read(
            h.ms, user_id=h.a, capture_id=cap2, link_id=str(_rows(h, cap2)[0]["id"])
        )
        == "nothing_to_read"
    )


def test_old_note_without_rows_is_not_read_until_edited(h):
    created, _ = captures.create_capture(
        h.ms, user_id=h.a, body=CaptureCreateRequest(text=f"old {L1}")
    )  # saved before the feature: no schedule call
    cap = created.capture_id
    assert _detail(h, cap).links == [] and _pending(h, cap) == []
    _edit(h, cap, text=f"old {L1} edited")
    assert len(_rows(h, cap)) == 1 and len(_pending(h, cap)) == 1


# ── the job ───────────────────────────────────────────────────────────


def test_job_reads_one_link_per_run_and_requeues_the_rest(h):
    cap = _save(h, f"{L1} {L2} {L3}")
    h.ms.execute("DELETE FROM user_batch_jobs WHERE kind = 'note_links'")
    _job(h, cap)
    assert h.calls == [L1]
    assert [r["state"] for r in _rows(h, cap)] == ["read", "waiting", "waiting"]
    queued = _pending(h, cap)
    assert len(queued) == 1 and queued[0]["run_after"] <= datetime.now(timezone.utc)
    _job(h, cap)
    _job(h, cap)
    assert h.calls == [L1, L2, L3]
    assert [r["state"] for r in _rows(h, cap)] == ["read", "read", "read"]


def test_requeued_job_runs_after_jobs_already_waiting(h):
    cap_b = _save(h, f"bob {L1}", user=h.b)  # bob's job has the lower id
    cap_a = _save(h, f"{L1} {L2}")
    # VERIFY-PLAN: park every other pending job first; claim_next is global, so jobs left by
    # earlier tests in a shared lane database (any kind, any member) would be claimed instead.
    h.ms.execute(
        "UPDATE user_batch_jobs SET run_after = now() + interval '1 day' "
        "WHERE status = 'pending' AND user_id NOT IN (%s, %s)",
        (h.a, h.b),
    )
    h.ms.execute(
        "UPDATE user_batch_jobs SET run_after = now() WHERE kind = 'note_links' AND user_id IN (%s, %s)",
        (h.a, h.b),
    )
    first = batch_queue.claim_next("t")
    assert first is not None and first.payload["capture_id"] == cap_b
    batch_queue.complete(first.id)
    second = batch_queue.claim_next("t")
    assert second.payload["capture_id"] == cap_a
    _job(h, cap_a)  # leaves L2 waiting and re-enqueues behind everything already queued
    h.ms.execute(
        "UPDATE user_batch_jobs SET run_after = now() WHERE kind = 'note_links' AND user_id IN (%s, %s)",
        (h.a, h.b),
    )
    batch_queue.complete(second.id)
    nxt = batch_queue.claim_next("t")
    assert nxt is not None and nxt.payload["capture_id"] == cap_a


def test_job_reads_new_link_and_writes_the_point_when_in_chat(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    row = _rows(h, cap)[0]
    assert (row["state"], row["recall_state"], row["page_title"]) == (
        "read",
        "current",
        "Heat pumps explained",
    )
    assert row["page_published"] == date(2025, 3, 4)
    (point,) = _points(h, cap)
    assert point["id"] == note_link_point_id(h.a, cap, L1)
    payload = point["payload"]
    assert payload["kind"] == "note_link" and payload["link_id"] == str(row["id"])
    assert payload["scope"] == "personal" and payload["user_id"] == h.a
    assert "note_id" not in payload
    audit = h.ms.fetch_all(
        "SELECT * FROM audit_log WHERE user_id = %s AND action_name = 'note_link.read'", (h.a,)
    )
    assert [(a["result_summary"], a["input_summary"]) for a in audit] == [("read", None)]
    # the note's own point survives the page point's arrival (gotcha 1)
    assert any(
        (p["payload"] or {}).get("note_id") for p in h.vs.scroll_collection(CONV, user_id=h.a)
    )


def test_job_reads_nothing_at_local_only(h):
    cap = _save(h, f"read {L1}")
    _level(h, "local_only")
    _job(h, cap)
    assert h.calls == []
    assert [(r["state"], r["reason"]) for r in _rows(h, cap)] == [("not_read", "privacy_level")]
    assert (
        h.ms.fetch_all(
            "SELECT 1 FROM audit_log WHERE user_id = %s AND action_name = 'note_link.read'", (h.a,)
        )
        == []
    )


def test_job_out_of_chat_stores_the_page_without_a_point(h):
    cap = _save(h, f"read {L1}")
    _edit(h, cap, in_chat=False)
    _job(h, cap)
    assert _rows(h, cap)[0]["state"] == "read" and _points(h, cap) == []
    _edit(h, cap, in_chat=True)  # back in: rewritten by the note's own sync
    assert len(_points(h, cap)) == 1


def test_switch_out_of_chat_deletes_page_points_and_back_in_rewrites_them(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    assert len(_points(h, cap)) == 1
    _edit(h, cap, in_chat=False)
    assert _points(h, cap) == [] and _rows(h, cap)[0]["recall_state"] == "current"
    _edit(h, cap, in_chat=True)
    assert len(_points(h, cap)) == 1


def test_login_wall_is_flagged_and_never_indexed(h):
    h.reads[L1] = _not_read("login_wall")
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    row = _rows(h, cap)[0]
    assert (row["state"], row["reason"], row["page_text"]) == ("not_read", "login_wall", None)
    assert _points(h, cap) == []
    detail = _detail(h, cap)
    assert detail.links[0].can_retry is False


def test_changed_link_removes_the_old_row_and_point(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    assert len(_points(h, cap)) == 1
    _edit(h, cap, text=f"read {L2} now")
    _job(h, cap)
    assert [(r["url"], r["state"]) for r in _rows(h, cap)] == [(L2, "read")]
    (point,) = _points(h, cap)
    assert point["id"] == note_link_point_id(h.a, cap, L2)


def test_removing_a_link_renumbers_the_rest(h):
    cap = _save(h, f"{L1} {L2} {L3}")
    for _ in range(3):
        _job(h, cap)
    _edit(h, cap, text=f"{L2} {L3}")
    _job(h, cap)
    assert [(r["url"], r["position"]) for r in _rows(h, cap)] == [(L2, 0), (L3, 1)]
    assert len(_points(h, cap)) == 2


def test_all_links_removed_removes_rows_and_points(h):
    cap = _save(h, f"{L1}")
    _job(h, cap)
    _edit(h, cap, text="no links now")
    _job(h, cap)
    assert _rows(h, cap) == [] and _points(h, cap) == []


def test_five_links_read_first_three(h):
    cap = _save(h, " ".join(f"https://example.org/p{i}" for i in range(5)))
    assert [r["position"] for r in _rows(h, cap)] == [0, 1, 2]


def test_job_skips_a_row_whose_link_changed_meanwhile(h, monkeypatch):
    cap = _save(h, f"read {L1}")

    def racing(url, *, stop_at=None):
        h.calls.append(url)
        h.ms.execute(
            "UPDATE capture_links SET url = %s WHERE capture_id = %s::uuid",
            ("https://example.org/new", cap),
        )
        return ARTICLE

    monkeypatch.setattr(link_reader, "read", racing)
    _job(h, cap)
    row = _rows(h, cap)[0]
    assert row["url"] == "https://example.org/new" and row["state"] == "waiting"


def test_job_on_deleted_note_purges_points_and_returns(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    h.ms.execute("DELETE FROM captures WHERE id = %s::uuid", (cap,))
    assert len(_points(h, cap)) == 1  # the rows cascaded, the point did not
    assert note_links.run_note_links(user_id=h.a, capture_id=cap, job_id=1) is False
    assert _points(h, cap) == []


def test_job_never_embeds_and_the_handlers_sync_writes_the_point(h, monkeypatch):
    cap = _save(h, f"read {L1}")
    embed_calls = []
    real = config.get_embedder()
    monkeypatch.setattr(
        real, "embed", lambda t: embed_calls.append(t) or [0.1] * _DIM, raising=False
    )
    due = note_links.run_note_links(user_id=h.a, capture_id=cap, job_id=1)
    assert due is True and embed_calls == [] and _points(h, cap) == []
    assert _rows(h, cap)[0]["recall_state"] == "catching_up"


def test_embed_failure_keeps_the_note_catching_up_and_the_next_sync_writes_it(h, monkeypatch):
    cap = _save(h, f"read {L1}")
    real = config.get_embedder()
    original = real.embed

    def broken(text):
        if "saved in a note" in text:
            raise RuntimeError("embedder down")
        return original(text)

    monkeypatch.setattr(real, "embed", broken, raising=False)
    _job(h, cap)
    assert _points(h, cap) == []
    row = h.ms.fetch_one(
        "SELECT recall_state, recall_error FROM captures WHERE id = %s::uuid", (cap,)
    )
    assert row["recall_state"] == "catching_up" and row["recall_error"].startswith(
        "link_embed_failed:"
    )
    assert _rows(h, cap)[0]["recall_state"] == "catching_up"
    monkeypatch.setattr(real, "embed", original, raising=False)
    capture_recall.reset_embedder_pause()
    capture_recall.sync_note_recall(h.ms, user_id=h.a, capture_id=cap)
    assert len(_points(h, cap)) == 1 and _rows(h, cap)[0]["recall_state"] == "current"


def test_link_sync_skipped_while_the_embedder_is_paused(h, monkeypatch):
    cap = _save(h, f"read {L1}")
    note_links.run_note_links(user_id=h.a, capture_id=cap, job_id=1)
    monkeypatch.setattr(capture_recall, "_embedder_open_until", time.monotonic() + 60)
    capture_recall.sync_note_recall(h.ms, user_id=h.a, capture_id=cap)
    row = h.ms.fetch_one(
        "SELECT recall_state, recall_error FROM captures WHERE id = %s::uuid", (cap,)
    )
    assert (row["recall_state"], row["recall_error"]) == ("catching_up", "embedder_paused")
    assert _points(h, cap) == []


def test_rate_limit_marks_busy_after_20_reads(h):
    for _ in range(20):
        assert note_links._read_limiter.check(h.a)
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    assert [(r["state"], r["reason"]) for r in _rows(h, cap)] == [("not_read", "busy")]
    assert _detail(h, cap).links[0].can_retry is True


def test_privacy_level_unreadable_retries_and_reads_the_level_once(h, monkeypatch):
    cap = _save(h, f"read {L1}")
    from services import privacy_mode

    calls = []

    def boom(uid):
        calls.append(uid)
        raise RuntimeError("store down")

    monkeypatch.setattr(privacy_mode, "effective_privacy_mode", boom)
    with pytest.raises(note_links.NoteLinksJobFailed) as err:
        note_links.run_note_links(user_id=h.a, capture_id=cap, job_id=1)
    assert str(err.value) == "privacy_unreadable" and len(calls) == 1
    assert _rows(h, cap)[0]["state"] == "waiting"


def test_two_jobs_for_one_note_leave_one_row_per_url(h):
    cap = _save(h, f"{L1} {L2}")
    _job(h, cap)
    _job(h, cap)
    _job(h, cap)
    rows = _rows(h, cap)
    assert [(r["url"], r["position"], r["state"]) for r in rows] == [
        (L1, 0, "read"),
        (L2, 1, "read"),
    ]
    assert len(_points(h, cap)) == 2


def test_job_exception_is_a_code_only_through_the_queue(h, monkeypatch, caplog):
    cap = _save(h, f"read {L1}")
    h.ms.execute("DELETE FROM user_batch_jobs WHERE kind <> 'note_links'")
    h.ms.execute("UPDATE user_batch_jobs SET run_after = now() WHERE kind = 'note_links'")

    def leaky(*a, **k):
        raise psycopg2.errors.CheckViolation(
            "new row violates check constraint. Failing row contains (https://secret.example/x, page words)"
        )

    monkeypatch.setattr(note_links, "_write_result", leaky)
    with caplog.at_level(logging.DEBUG):
        batch_queue._run_one_tick("t")
    job = h.ms.fetch_one(
        "SELECT status, error FROM user_batch_jobs WHERE kind = 'note_links' AND payload->>'capture_id' = %s",
        (cap,),
    )
    assert "secret.example" not in (job["error"] or "") and "page words" not in (job["error"] or "")
    assert "note_links_failed:CheckViolation" in (job["error"] or "")
    assert "secret.example" not in caplog.text and "page words" not in caplog.text
    with pytest.raises(note_links.NoteLinksJobFailed) as err:
        note_links.run_note_links(user_id=h.a, capture_id=cap, job_id=1)
    assert err.value.__suppress_context__ is True and err.value.__cause__ is None


# ── "Read the page", the dead-job rule ───────────────────────────────


def test_dead_job_reads_failed_not_unreachable(h):
    cap = _save(h, f"read {L1}")
    h.ms.execute("UPDATE capture_links SET updated_at = now() - interval '5 minutes'")
    assert _detail(h, cap).links[0].state == "waiting"  # a job is pending
    h.ms.execute("DELETE FROM user_batch_jobs WHERE kind = 'note_links'")
    link = _detail(h, cap).links[0]
    assert (link.state, link.reason, link.can_retry) == ("not_read", "failed", True)
    # recent rows get the grace
    h.ms.execute("UPDATE capture_links SET updated_at = now()")
    assert _detail(h, cap).links[0].state == "waiting"


def test_job_dying_before_reconcile_leaves_failed_rows_with_a_button(h):
    cap = _save(h, f"read {L1}")
    h.ms.execute("UPDATE capture_links SET updated_at = now() - interval '5 minutes'")
    h.ms.execute("DELETE FROM user_batch_jobs WHERE kind = 'note_links'")  # three attempts used
    assert [(l.state, l.reason, l.can_retry) for l in _detail(h, cap).links] == [
        ("not_read", "failed", True)
    ]


def test_request_read_clears_every_waiting_column(h):
    h.reads[L1] = _not_read("bot_challenge")
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    h.ms.execute("UPDATE capture_links SET read_at = now() - interval '1 day'")
    link = _detail(h, cap).links[0]
    assert link.reason == "bot_challenge" and link.can_retry
    assert note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=link.id) == "queued"
    row = _rows(h, cap)[0]
    assert (row["state"], row["reason"], row["read_at"], row["member_asked"]) == (
        "waiting",
        None,
        None,
        True,
    )
    assert len(_pending(h, cap)) == 1


def test_request_read_statuses_and_isolation(h):
    h.reads[L1] = _not_read("login_wall")
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    link_id = _detail(h, cap).links[0].id
    assert (
        note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=link_id)
        == "nothing_to_read"
    )
    with pytest.raises(HTTPException) as err:
        note_links.request_read(h.ms, user_id=h.b, capture_id=cap, link_id=link_id)
    assert err.value.detail == {"error": "capture_not_found"}
    other = _save(h, f"read {L2}")
    with pytest.raises(HTTPException) as err:
        note_links.request_read(h.ms, user_id=h.a, capture_id=other, link_id=link_id)
    assert err.value.detail == {"error": "link_not_found"}
    with pytest.raises(HTTPException):
        note_links.request_read(h.ms, user_id=h.a, capture_id="nope", link_id=link_id)
    _level(h, "local_only")
    assert (
        note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=link_id)
        == "privacy_level"
    )


def test_can_retry_privacy_level_only_when_the_level_allows_now(h):
    _level(h, "local_only")
    cap = _save(h, f"read {L1}")
    assert _detail(h, cap).links[0].can_retry is False
    _level(h, "allow_lookups")
    assert _detail(h, cap).links[0].can_retry is True  # no back-fill: only the press reads it
    assert h.calls == []


def test_private_looking_link_is_not_read_until_asked_and_only_that_link(h):
    private = "https://example.org/reset?token=abc"
    h.reads[L1] = _not_read("unreachable")
    cap = _save(h, f"{L1} {private}")
    _job(h, cap)  # reads L1 (unreachable), then the private one is skipped
    _job(h, cap)
    assert h.calls == [L1]
    states = {r["url"]: (r["state"], r["reason"]) for r in _rows(h, cap)}
    assert states == {L1: ("not_read", "unreachable"), private: ("not_read", "private_link")}
    ids = {l.url: l.id for l in _detail(h, cap).links}
    assert note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=ids[L1]) == "queued"
    asked = {r["url"]: r["member_asked"] for r in _rows(h, cap)}
    assert asked == {L1: True, private: False}
    _job(h, cap)
    assert h.calls == [L1, L1]  # the neighbour stayed closed
    assert {r["url"]: r["reason"] for r in _rows(h, cap)}[private] == "private_link"
    # the member's own press on the private link reads it once
    assert (
        note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=ids[private]) == "queued"
    )
    _job(h, cap)
    assert h.calls[-1] == private
    row = next(r for r in _rows(h, cap) if r["url"] == private)
    assert row["state"] == "read" and row["member_asked"] is False


def test_a_private_looking_link_added_later_is_skipped_by_the_job_itself(h):
    """The reconcile creates a ``waiting`` row for a link added to a note that has rows; the
    job, not the save, must refuse to open it (the save only guards a note's first links)."""
    private = "https://example.org/confirm/abc"
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    _edit(h, cap, text=f"read {L1} and {private}")
    _job(h, cap)
    assert h.calls == [L1]
    row = next(r for r in _rows(h, cap) if r["url"] == private)
    assert (row["state"], row["reason"]) == ("not_read", "private_link")


def test_stale_press_is_not_consent(h):
    private = "https://example.org/unsubscribe/abc"
    cap = _save(h, f"{private}")
    _job(h, cap)
    link_id = _detail(h, cap).links[0].id
    note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=link_id)
    h.ms.execute("UPDATE capture_links SET updated_at = now() - interval '20 minutes'")
    _job(h, cap)
    row = _rows(h, cap)[0]
    assert (row["state"], row["reason"], row["member_asked"]) == ("not_read", "private_link", False)
    assert h.calls == []


# VERIFY-PLAN: the re-numbering in the reconcile sets updated_at; the stale-press reset must
# run before it, or an old press looks fresh again (verification finding).
def test_stale_press_is_not_renewed_by_a_renumbering(h):
    private = "https://example.org/unsubscribe/abc"
    cap = _save(h, f"{private}")
    _job(h, cap)
    link_id = _detail(h, cap).links[0].id
    note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=link_id)
    h.ms.execute(
        "UPDATE capture_links SET updated_at = now() - interval '20 minutes' "
        "WHERE capture_id = %s::uuid",
        (cap,),
    )
    _edit(h, cap, text=f"{L1} {private}")  # a new link before it: the private row moves to 1
    _job(h, cap)
    _job(h, cap)
    by_url = {r["url"]: r for r in _rows(h, cap)}
    assert (by_url[private]["state"], by_url[private]["reason"]) == ("not_read", "private_link")
    assert by_url[private]["member_asked"] is False
    assert private not in h.calls


def test_learn_text_and_hash_are_unchanged_by_a_read_page(h):
    cap = _save(h, f"read {L1}")
    before = captures.learn_text_hash(captures.capture_recall_text(_detail(h, cap)))
    _job(h, cap)
    detail = _detail(h, cap)
    assert captures.learn_text_hash(captures.capture_recall_text(detail)) == before
    assert "refrigerant" not in captures.capture_recall_text(detail)


# ── recall, search, delete ───────────────────────────────────────────


def _summary_for(title="Heat pumps explained", host="example.org", text=ARTICLE.text) -> str:
    return note_links._link_summary_text(title, host, text)


def test_link_note_is_found_by_page_recall_and_notes_search_not_by_memory(h):
    cap = _save(h, f"read later {L1}")
    _job(h, cap)
    q = _summary_for()
    hits = memory.retrieve_note_pages(q, user_id=h.a, boundary=None, threshold=0.4)
    assert [(x.kind, x.host) for x in hits] == [("note_link", "example.org")]
    assert all(x.kind != "note_link" for x in memory.retrieve_context(q, limit=10, user_id=h.a))
    assert memory.retrieve_note_pages(q, user_id=h.b, boundary=None, threshold=0.4) == []
    items, _ = captures.list_captures(
        h.ms, user_id=h.a, scope=None, limit=50, offset=0, q="refrigerant"
    )
    assert [i.id for i in items] == [cap]
    assert items[0].link_page_title == "Heat pumps explained" and items[0].link_not_read is False


def test_notes_search_stays_per_member_and_matches_the_page_title(h):
    h.reads["https://example.org/b"] = LinkReadResult(
        "read", None, "Daikin manual", "Daikin", None, "refrigerant words " * 30
    )
    cap_b = _save(h, "bob reads https://example.org/b", user=h.b)
    _job(h, cap_b, user=h.b)
    cap_a = _save(h, f"alice {L1}")
    _job(h, cap_a)

    def hits(user, q):
        return [
            i.id
            for i in captures.list_captures(
                h.ms, user_id=user, scope=None, limit=50, offset=0, q=q
            )[0]
        ]

    assert hits(h.a, "daikin") == [] and hits(h.b, "daikin") == [cap_b]
    assert hits(h.a, "refrigerant") == [cap_a]  # alice's own page, never bob's
    assert hits(h.b, "refrigerant") == [cap_b]
    assert hits(h.a, "zz") == []  # two characters: the page arm is off


def test_not_read_card_mark_only_for_a_failure_other_than_the_privacy_level(h):
    h.reads[L1] = _not_read("unreachable")
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    item = captures.list_captures(h.ms, user_id=h.a, scope=None, limit=5, offset=0)[0][0]
    assert item.link_not_read is True and item.link_page_title is None
    _level(h, "local_only")
    cap2 = _save(h, f"read {L2}")
    item2 = next(
        i
        for i in captures.list_captures(h.ms, user_id=h.a, scope=None, limit=5, offset=0)[0]
        if i.id == cap2
    )
    assert item2.link_not_read is False


def test_delete_removes_points_and_rows(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    capture_recall.delete_note(h.ms, user_id=h.a, capture_id=cap)
    assert _points(h, cap) == [] and _rows(h, cap) == []


def test_delete_of_an_out_of_chat_note_purges_its_page_points(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    h.ms.execute(
        "UPDATE captures SET in_chat = FALSE WHERE id = %s::uuid", (cap,)
    )  # never re-synced
    assert len(_points(h, cap)) == 1
    capture_recall.delete_note(h.ms, user_id=h.a, capture_id=cap)
    assert _points(h, cap) == []


def test_delete_fails_closed_when_a_page_point_cannot_be_deleted(h, monkeypatch):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    real = h.vs.delete_where

    def broken(collection, flt):
        if "link_capture" in repr(flt):
            raise RuntimeError("qdrant down")
        return real(collection, flt)

    monkeypatch.setattr(h.vs, "delete_where", broken)
    with pytest.raises(capture_recall.RecallDeleteUnavailable):
        capture_recall.delete_note(h.ms, user_id=h.a, capture_id=cap)
    assert h.ms.fetch_one("SELECT 1 AS x FROM captures WHERE id = %s::uuid", (cap,)) is not None
    assert len(_rows(h, cap)) == 1


def test_delete_rolled_back_after_the_link_purge_marks_link_rows_due(h, monkeypatch):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    real = capture_recall._purge_personal_point
    monkeypatch.setattr(capture_recall, "_purge_personal_point", lambda *a, **k: False)
    with pytest.raises(capture_recall.RecallDeleteUnavailable):
        capture_recall.delete_note(h.ms, user_id=h.a, capture_id=cap)
    assert _points(h, cap) == []  # the purge had already happened
    assert _rows(h, cap)[0]["recall_state"] == "catching_up"
    monkeypatch.setattr(capture_recall, "_purge_personal_point", real)
    capture_recall.sync_note_recall(h.ms, user_id=h.a, capture_id=cap)
    assert len(_points(h, cap)) == 1


def test_rewrite_after_owner_change_leaves_one_point(h):
    cap = _save(h, f"read {L1}")
    _job(h, cap)
    (old,) = _points(h, cap)
    # a default-user claim changes the owner on the point and the rows, not the point id
    this_page = {"must": [{"key": "link_id", "match": {"value": old["payload"]["link_id"]}}]}
    h.vs.set_payload(CONV, {"user_id": "someone-before"}, this_page)
    h.ms.execute(
        "UPDATE capture_links SET recall_state = 'catching_up' WHERE capture_id = %s::uuid", (cap,)
    )
    capture_recall.sync_note_recall(h.ms, user_id=h.a, capture_id=cap)
    assert len(_points(h, cap)) == 1


def test_integrity_does_not_report_live_page_points_but_does_report_orphans(h):
    from services.integrity import checks

    cap = _save(h, f"read {L1}")
    _job(h, cap)
    points = h.vs.scroll_collection(CONV, user_id=h.a)
    page = next(p for p in points if (p["payload"] or {}).get("link_id"))
    assert checks._conversation_source(page["payload"]) == (
        "capture_links",
        page["payload"]["link_id"],
    )

    def iter_points(name, payload_fields=None, **kw):
        return [dict(page)]

    stats = checks.RunStats() if hasattr(checks, "RunStats") else None
    live = list(checks._conversation_findings(iter_points, stats))
    assert live == []
    orphan = {"id": str(uuid.uuid4()), "payload": {**page["payload"], "link_id": str(uuid.uuid4())}}
    found = list(checks._conversation_findings(lambda *a, **k: [orphan], stats))
    assert [f.detail["source"] for f in found] == ["capture_links"]


# ── migration constraints ────────────────────────────────────────────


def test_migration_constraints_hold(h):
    cap = _save(h, "no links")
    uid = h.a

    def insert(url, position, state="waiting", reason=None, text=None):
        h.ms.execute(
            "INSERT INTO capture_links (capture_id, user_id, url, position, state, reason, page_text) "
            "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s)",
            (cap, uid, url, position, state, reason, text),
        )

    with pytest.raises(psycopg2.errors.CheckViolation):
        insert("https://x.org/1", 0, state="read", text=None)
    with pytest.raises(psycopg2.errors.CheckViolation):
        insert("https://x.org/2", 0, state="not_read", reason=None)
    with pytest.raises(psycopg2.errors.CheckViolation):
        insert("https://x.org/3", 3)
    with pytest.raises(psycopg2.errors.CheckViolation):
        insert("https://x.org/4", 0, state="not_read", reason="made_up")
    insert("https://x.org/a", 0)
    with pytest.raises(psycopg2.errors.UniqueViolation):
        insert("https://x.org/a", 1)  # same (capture, url)
    with pytest.raises(psycopg2.errors.UniqueViolation):
        insert("https://x.org/b", 0)  # same position, at commit
    # re-numbering inside one transaction commits
    insert("https://x.org/b", 1)
    with h.ms.transaction():
        h.ms.execute(
            "UPDATE capture_links SET position = 1 WHERE url = 'https://x.org/a' AND capture_id = %s::uuid",
            (cap,),
        )
        h.ms.execute(
            "UPDATE capture_links SET position = 0 WHERE url = 'https://x.org/b' AND capture_id = %s::uuid",
            (cap,),
        )
    assert [r["url"] for r in _rows(h, cap)] == ["https://x.org/b", "https://x.org/a"]


def test_search_time_on_a_seeded_corpus(h, capsys):
    """300 notes x 3 read pages of 20 000 characters for one member."""
    ms = h.ms
    ms.execute(
        "INSERT INTO captures (user_id, status, capture_type, text, source_channel, in_chat, recall_state) "
        "SELECT %s, 'indexed', 'text', 'note ' || g, 'lumogis_web', TRUE, 'current' FROM generate_series(1, 300) g",
        (h.a,),
    )
    ms.execute(
        "INSERT INTO capture_links (capture_id, user_id, url, position, state, page_title, page_text) "
        "SELECT c.id, c.user_id, 'https://example.org/' || c.id || '/' || p, p, 'read', 'Page ' || p, "
        "repeat(md5(c.id::text || p::text) || ' ', 600) || CASE WHEN c.text = 'note 7' AND p = 0 THEN ' refrigerant' ELSE '' END "
        "FROM captures c, generate_series(0, 2) p WHERE c.user_id = %s",
        (h.a,),
    )
    ms.execute("ANALYZE capture_links")

    def run(q):
        t = []
        for _ in range(5):
            started = time.perf_counter()
            items, _ = captures.list_captures(ms, user_id=h.a, scope=None, limit=50, offset=0, q=q)
            t.append(time.perf_counter() - started)
        return statistics.median(t), items

    median, items = run("refrigerant")
    assert [i.text for i in items] == ["note 7"]
    assert median <= 0.3, f"page search took {median:.3f}s"
    two, _ = run("re")
    plan = ms.fetch_all(
        "EXPLAIN SELECT c.id FROM captures c WHERE c.user_id = %s AND (c.title ILIKE %s OR (true AND c.id IN "
        "(SELECT l.capture_id FROM capture_links l WHERE l.state = 'read' AND l.user_id = %s AND (l.page_title ILIKE %s OR l.page_text ILIKE %s))))",
        (h.a, "%refrigerant%", h.a, "%refrigerant%", "%refrigerant%"),
    )
    size = ms.fetch_one("SELECT pg_relation_size('capture_links_search_trgm_idx') AS n")["n"]
    print(
        f"\nLUM-1102 search: 3+ chars median {median * 1000:.0f} ms, 2 chars {two * 1000:.0f} ms, trigram index {size} bytes"
    )
    print("\n".join(str(list(r.values())[0]) for r in plan))
    with capsys.disabled():
        pass


def test_a_redirect_to_a_private_link_is_stored_as_private_link_until_asked(h, monkeypatch):
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/s":
            return streamed_response(302, headers={"location": "/confirm/abc"})
        return streamed_response(404, headers={"content-type": "text/html"}, content=b"<html/>")

    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(link_reader, "read", _REAL_READ)
    monkeypatch.setattr(
        link_reader,
        "fetch_page",
        functools.partial(fetch_page, transport=httpx.MockTransport(handler)),
    )
    cap = _save(h, "see https://example.org/s")
    _job(h, cap)
    row = _rows(h, cap)[0]
    assert (row["state"], row["reason"]) == ("not_read", "private_link")
    assert seen == ["/s"]
    link = _detail(h, cap).links[0]
    assert link.can_retry is True
    assert note_links.request_read(h.ms, user_id=h.a, capture_id=cap, link_id=link.id) == "queued"
    _job(h, cap)
    assert seen == ["/s", "/s", "/confirm/abc"]
    assert _rows(h, cap)[0]["reason"] != "private_link"
