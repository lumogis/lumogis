# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""An answer's card on a real Postgres (LUM-1212): migration 140, saved and read, the member's
press or No, no copy on a fork, and the card in an export and its import.
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from auth import UserContext
from fastapi import HTTPException
from models.api_v1 import MessageProposalRequest
from routes.api_v1 import conversations as routes
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401
from tests.integration.test_user_erasure_live import stores  # noqa: F401
from tests.integration.test_user_import_live import env  # noqa: F401

from services import conversations as conv

_MIG = Path(__file__).resolve().parents[3] / "postgres" / "migrations" / "140-chat-proposals.sql"

CARD = {
    "kind": "note",
    "source": {"kind": "document", "title": "Letter.pdf", "document_id": None, "quote": ""},
    "state": "open",
    "id": "11111111-1111-4111-8111-111111111111",
    "title": "Plumber",
    "text": "0400 111 222",
    "lines_dropped": 0,
}


def _turn(uid: str, proposal: dict | None = CARD) -> tuple[str, str]:
    cid, mid = str(uuid.uuid4()), str(uuid.uuid4())
    ids = conv.begin_turn(
        user_id=uid,
        conversation_id=cid,
        user_message_id=mid,
        after_message_id=None,
        question="make a note",
        seed=[],
        model="Lumogis",
    )
    conv.finish_turn(
        user_id=uid,
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="I wrote a note.",
        status="complete",
        proposal=proposal,
    )
    return cid, ids.assistant_message_id


def _card(uid: str, cid: str):
    return conv.get_conversation(UserContext(user_id=uid), cid).messages[-1].proposal


def _put(uid: str, cid: str, mid: str, state: str):
    body = MessageProposalRequest(state=state)
    return routes.set_proposal_state(cid, mid, body, UserContext(user_id=uid))


def _refused(uid: str, cid: str, mid: str, state: str) -> tuple[int, str]:
    with pytest.raises(HTTPException) as caught:
        _put(uid, cid, mid, state)
    return caught.value.status_code, caught.value.detail["error"]


def test_the_migration_runs_twice(env):
    env.ms.execute(_MIG.read_text())
    env.ms.execute(_MIG.read_text())


def test_saved_read_and_the_member_s_press_or_no(env):
    uid, other = env.member("anna"), env.member("ben")
    cid, mid = _turn(uid)
    assert _card(uid, cid).model_dump(exclude={"source"})["text"] == "0400 111 222"

    assert _refused(other, cid, mid, "done") == (404, "conversation_not_found")
    assert _put(uid, cid, mid, "done").state == "done"
    assert _card(uid, cid).state == "done"
    assert _put(uid, cid, mid, "done").state == "done"
    assert _refused(uid, cid, mid, "declined") == (409, "already_done")

    cid, mid = _turn(uid)
    assert _put(uid, cid, mid, "declined").state == "declined"
    assert _card(uid, cid) is None
    assert _refused(uid, cid, mid, "done") == (404, "message_not_found")

    cid, mid = _turn(uid, proposal=None)
    assert _refused(uid, cid, mid, "done") == (404, "message_not_found")


def test_a_card_this_core_cannot_read_is_dropped_not_fatal(env):
    uid = env.member()
    cid, _ = _turn(uid, proposal={"kind": "email_draft", "state": "open"})
    assert _card(uid, cid) is None


def test_a_fork_has_no_card(env):
    uid = env.member()
    cid, mid = _turn(uid)
    fork = conv.fork_conversation(UserContext(user_id=uid), cid, mid)
    assert _card(uid, fork.conversation_id) is None and _card(uid, cid) is not None


def test_an_export_brings_the_card_and_points_it_at_the_new_document(env):
    uid = env.member()
    number = env.ms.fetch_one(
        "INSERT INTO file_index (user_id, file_path, file_hash, file_type, chunk_count) "
        "VALUES (%s, %s, 'h', 'pdf', 1) RETURNING id",
        (uid, f"/data/{uid}/letter.pdf"),
    )["id"]
    source = {**CARD["source"], "document_id": number}
    _turn(uid, {**CARD, "source": source})
    _turn(uid, {**CARD, "source": {**source, "document_id": number + 100000}})

    archive = env.export(uid)
    env.delete_rows(uid)  # a restore on a home that no longer has them
    new = env.load(archive).new_user_id

    rows = env.ms.fetch_all(
        "SELECT proposal->'source'->>'document_id' AS d FROM web_messages "
        "WHERE user_id = %s AND proposal IS NOT NULL ORDER BY seq",
        (new,),
    )
    mine = env.ms.fetch_one("SELECT id FROM file_index WHERE user_id = %s", (new,))["id"]
    assert sorted(r["d"] or "" for r in rows) == ["", str(mine)]
