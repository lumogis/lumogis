# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Two requests, one ``client_id``: one wins, the other replays (LUM-977).

Real Postgres. Each thread waits on a barrier **after** its replay SELECT has
returned and **before** its INSERT, so both pass the SELECT before either
inserts. Without ``ON CONFLICT … DO NOTHING`` the loser hits the unique index
and the request fails, every time and not by chance.

Skips without a backend on a laptop; fails under
``scripts/test-env.sh run --tier 2`` (``LUMOGIS_REQUIRE_INTEGRATION_DB=1``).
"""

from __future__ import annotations

import threading
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from models.api_v1 import CaptureCreateRequest

from services import captures
from services import media_storage


@pytest.fixture
def member(live_stores, monkeypatch, tmp_path):
    ms, _vs = live_stores
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path.resolve())
    uid = f"lum977-race-{uuid.uuid4().hex[:8]}"
    ms.execute(
        "INSERT INTO users (id, email, password_hash, role, disabled, allows_shared) "
        "VALUES (%s, %s, %s, 'user', FALSE, TRUE)",
        (uid, f"{uid}@home.lan", "not-a-real-hash"),
    )
    try:
        yield SimpleNamespace(ms=ms, uid=uid, root=tmp_path)
    finally:
        for sql in (
            "DELETE FROM capture_attachments WHERE user_id = %s",
            "DELETE FROM captures WHERE user_id = %s",
            "DELETE FROM users WHERE id = %s",
        ):
            ms.execute(sql, (uid,))


def _barrier_after_replay_select(ms, monkeypatch, needle: str) -> threading.Barrier:
    """Wrap ``fetch_one`` so each thread waits once, right after its replay SELECT."""
    barrier = threading.Barrier(2, timeout=10)
    local = threading.local()
    real = ms.fetch_one

    def fetch_one(query, params=None):
        out = real(query, params)
        q = " ".join(query.split())
        if q.startswith("SELECT") and needle in q and not getattr(local, "waited", False):
            local.waited = True
            barrier.wait()
        return out

    monkeypatch.setattr(ms, "fetch_one", fetch_one)
    return barrier


def _run_two(fn) -> list:
    results: list = [None, None]

    def work(i: int) -> None:
        try:
            results[i] = fn()
        except HTTPException as exc:  # a 500 here is the failure under test
            results[i] = exc

    threads = [threading.Thread(target=work, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "a request hung"
    return results


def test_two_creates_of_one_client_id_answer_201_and_200(member, monkeypatch):  # RL1
    client_id = str(uuid.uuid4())
    _barrier_after_replay_select(member.ms, monkeypatch, "local_client_id = %s")

    results = _run_two(
        lambda: captures.create_capture(
            member.ms, user_id=member.uid, body=CaptureCreateRequest(client_id=client_id)
        )
    )

    assert not any(isinstance(r, HTTPException) for r in results), results
    assert sorted(code for _body, code in results) == [200, 201]
    assert results[0][0].capture_id == results[1][0].capture_id
    rows = member.ms.fetch_all(
        "SELECT id FROM captures WHERE user_id = %s AND local_client_id = %s",
        (member.uid, client_id),
    )
    assert len(rows) == 1


def test_two_uploads_of_one_client_attachment_id_answer_201_and_200(  # RL2
    member, monkeypatch
):
    created, _ = captures.create_capture(
        member.ms, user_id=member.uid, body=CaptureCreateRequest(text="race")
    )
    attachment_client_id = str(uuid.uuid4())
    _barrier_after_replay_select(member.ms, monkeypatch, "client_attachment_id = %s")

    results = _run_two(
        lambda: captures.add_capture_attachment(
            member.ms,
            user_id=member.uid,
            capture_id=created.capture_id,
            content=b"\x89PNG\r\n\x1a\n" + b"\x00" * 8,
            mime_type="image/png",
            original_filename="a.png",
            client_attachment_id=attachment_client_id,
        )
    )

    assert not any(isinstance(r, HTTPException) for r in results), results
    assert sorted(code for _body, code in results) == [200, 201]
    assert results[0][0].id == results[1][0].id
    rows = member.ms.fetch_all(
        "SELECT id FROM capture_attachments WHERE user_id = %s AND capture_id = %s::uuid",
        (member.uid, created.capture_id),
    )
    assert len(rows) == 1
    assert len(list(member.root.rglob("blob.png"))) == 1
