# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Saved chats with cleaned answers on real Postgres (LUM-1126, migration 117).

The routes, the chat tables, the privacy settings and the household's names are real. The
online model, the text cleaner and the document search are the fakes of
``tests/test_cleaned_question.py``. Skips when no Postgres is reachable.
"""

from __future__ import annotations

import json
import uuid

import pytest
from auth import UserContext
from psycopg2.extras import Json
from tests.integration.test_chat_route_live import ms  # noqa: F401 - fixture
from tests.test_cleaned_question import CHAT
from tests.test_cleaned_question import _Online
from tests.test_cleaned_question import _sse
from tests.test_cleaned_question import client  # noqa: F401 - fixture
from tests.test_cleaned_question import w  # noqa: F401 - fixture

import config
from services import cleaned_question as cq
from services import conversations as conv
from services import privacy_mode

ME = "default"
USER = UserContext(user_id=ME, is_authenticated=True, role="admin")
_REAL_HOUSEHOLD = cq._household
_REAL_HEALTH = privacy_mode.health_may_go_online


class Saved:
    def __init__(self, client, ms, world):  # noqa: F811
        self.client, self.ms, self.world = client, ms, world
        self.cid = str(uuid.uuid4())

    def preview(self, question=None, **extra):
        body = {"model": "claude", "conversation_id": self.cid, "question": question, **extra}
        resp = self.client.post(CHAT, json=body)
        assert resp.status_code == 200, resp.text
        return resp.json()

    def send(self, preview, *, after=None, status=200):
        resp = self.client.post(
            f"{CHAT}/{preview['id']}/send",
            json={
                "digest": preview["digest"],
                "user_message_id": str(uuid.uuid4()),
                "after_message_id": after,
            },
        )
        assert resp.status_code == status, resp.text
        if status != 200:
            return None
        return _sse(resp)[0]["lumogis"]["conversation"]["assistant_message_id"]

    def ask(self, question, *, reply="ok", after=None, **extra):
        _Online.reply = reply
        made = self.preview(question, **extra)
        assert made["state"] == "ready", made
        return self.send(made["preview"], after=after)

    def detail(self, cid=None):
        return self.client.get(f"/api/v1/conversations/{cid or self.cid}").json()

    def row(self, message_id):
        return self.ms.fetch_one(
            "SELECT * FROM web_messages WHERE message_id = %s::uuid", (message_id,)
        )

    def home_answer(self, text, *, after, question="And at home?", **columns):
        """A turn answered at home, as the ordinary chat saves it."""
        ids = conv.begin_turn(
            user_id=ME,
            conversation_id=self.cid,
            user_message_id=str(uuid.uuid4()),
            after_message_id=after,
            question=question,
            seed=[],
            model="gemma-standard",
        )
        columns = {"content": text, "status": "complete", "route_path": "local", **columns}
        self.ms.execute(
            f"UPDATE web_messages SET {', '.join(f'{c} = %s' for c in columns)} "
            "WHERE message_id = %s::uuid",
            (
                *(Json(v) if isinstance(v, list) else v for v in columns.values()),
                ids.assistant_message_id,
            ),
        )
        return ids.assistant_message_id


@pytest.fixture
def saved(w, client, ms, monkeypatch):  # noqa: F811
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    monkeypatch.setattr(cq, "_household", _REAL_HOUSEHOLD)
    monkeypatch.setattr(privacy_mode, "health_may_go_online", _REAL_HEALTH)
    before = ms.fetch_one("SELECT value FROM app_settings WHERE key = 'privacy_mode'")
    ms.execute(
        "INSERT INTO app_settings (key, value) VALUES ('privacy_mode', 'allow_cleaned') "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
    )
    chat = Saved(client, ms, w)
    try:
        yield chat
    finally:
        ms.execute("DELETE FROM app_settings WHERE key = 'privacy_mode'")
        if before:
            ms.execute(
                "INSERT INTO app_settings (key, value) VALUES ('privacy_mode', %s)",
                (before["value"],),
            )
        ms.execute("DELETE FROM privacy_user_settings WHERE user_id = %s", (ME,))
        ms.execute("DELETE FROM entities WHERE 'lum1126' = ANY(context_tags)")
        ms.execute("DELETE FROM file_index WHERE file_hash = 'lum1126'")
        ms.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (chat.cid,))
        ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (chat.cid,))


def test_a_cleaned_turn_is_saved_with_what_was_sent(saved):
    saved.world.cleaner.known = [("PERSON", "Maria Lopez")]
    answer = saved.ask("Is Maria Lopez home?", reply="[PERSON_1] is home.")
    detail = saved.detail()
    assert [m["content"] for m in detail["messages"]] == [
        "Is Maria Lopez home?",
        "Maria Lopez is home.",
    ]
    assert detail["model"] == "auto"  # the next message does not go online by itself
    assert detail["messages"][-1]["route"] == {
        "path": "cleaned",
        "auto": False,
        "model": "claude",
        "reasons": [],
        "kept_local_sent": False,
        "hidden_items": 1,
    }
    assert saved.row(answer)["route_kept_local_seen"] is True
    sent = saved.client.get(f"{CHAT}/sent/{saved.cid}/{answer}").json()
    assert sent["text"] == _Online.calls[0]["messages"][0]["content"] == "Is [PERSON_1] home?"
    assert sent["system"] == _Online.calls[0]["system"]
    assert [(i["label"], i["value"]) for i in sent["items"]] == [("[PERSON_1]", "Maria Lopez")]
    question = detail["messages"][0]["message_id"]
    for cid, mid in ((saved.cid, question), (str(uuid.uuid4()), answer)):
        assert saved.client.get(f"{CHAT}/sent/{cid}/{mid}").status_code == 404
    assert conv.sent_text("bob", saved.cid, answer) is None
    assert cq.is_cleaned_answer(ME, "Maria Lopez is home.")


def test_a_person_keeps_the_label_and_the_answer_goes_cleaned(saved):
    saved.world.cleaner.known = [("PERSON", "Maria Lopez"), ("PERSON", "Tom Berg")]
    first = saved.ask("Is Maria Lopez home?", reply="[PERSON_1] is home.")
    saved.ask("And Tom Berg with Maria?", after=first)
    assert _Online.calls[1]["messages"][0]["content"] == (
        "Earlier in this chat:\n\nMember: Is [PERSON_1] home?\n\nAnswer: [PERSON_1] is home."
        "\n\nThe question:\nAnd [PERSON_2] with [PERSON_1]?"
    )


def test_a_fork_keeps_the_labels_and_what_was_sent(saved):
    saved.world.cleaner.known = [("PERSON", "Maria Lopez")]
    answer = saved.ask("Is Maria Lopez home?")
    copy = conv.fork_conversation(USER, saved.cid, answer)
    cid = str(copy.conversation_id)
    try:
        copied = saved.detail(cid)["messages"][-1]
        assert copied["route"]["hidden_items"] == 1
        assert saved.client.get(f"{CHAT}/sent/{cid}/{copied['message_id']}").status_code == 200
    finally:
        saved.ms.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (cid,))
        saved.ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))


def _document(saved, path, head):
    saved.world.heads[path] = head
    saved.world.classes[path] = cq.routing.DataClass.library
    row = saved.ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
        "VALUES (%s, 'lum1126', 'txt', %s) RETURNING id",
        (path, ME),
    )
    return {"document_id": row["id"], "file_path": path, "chunk_index": 0, "snippet": head[:200]}


def _searched(count):
    return [{"kind": "documents", "label": "Searched your documents", "count": count}]


def test_an_answer_from_home_goes_only_when_core_knows_its_sources(saved):
    letter = _document(saved, f"/x/{uuid.uuid4()}/letter.txt", "The fence is two metres high.")
    payslip = _document(
        saved, f"/x/{uuid.uuid4()}/march.pdf", "PAYSLIP Gross pay 1.00 Net pay 2.00"
    )
    cases = [
        ("from nothing", {}, None),
        (
            "from the letter",
            {"steps": _searched(1), "source_refs": [letter]},
            None,
        ),
        ("from the payslip", {"steps": _searched(1), "source_refs": [payslip]}, "money_paper"),
        ("from two, one saved", {"steps": _searched(2), "source_refs": [letter]}, "unsure"),
        ("saw a photo", {"route_kept_local_seen": True}, "unsure"),
        ("before routes were saved", {"route_path": None}, "unsure"),
        (
            "used a tool",
            {"steps": [{"kind": "tool", "label": "Looked at your calendar", "count": 1}]},
            "unsure",
        ),
    ]

    def forget_chat():
        saved.ms.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (saved.cid,))
        saved.ms.execute(
            "DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (saved.cid,)
        )

    # A chat for each case: after one answer that stays home, the later ones stay as well.
    for text, columns, reason in cases:
        forget_chat()
        saved.cid = str(uuid.uuid4())
        saved.home_answer(f"Answer {text}.", after=None, **columns)
        made = saved.preview("What now?")
        assert made["state"] == "ready"
        sent = f"Answer {text}." in made["preview"]["text"]
        assert sent is (reason is None), text
        if reason:
            assert reason in [x["reason"] for x in made["left_out"]], text
    # Also a follow-up that Core knows no source for, after the payslip.
    forget_chat()
    saved.cid = str(uuid.uuid4())
    paid = saved.home_answer(
        "You earned 1.00.", after=None, steps=_searched(1), source_refs=[payslip]
    )
    saved.home_answer("About 12.00 a year.", after=paid)
    made = saved.preview("What now?")["preview"]
    assert "1.00" not in made["text"] and "12.00" not in made["text"]
    # A chat inside a project: its instructions and files are in every answer.
    forget_chat()
    saved.cid = str(uuid.uuid4())
    saved.home_answer("Answer from nothing.", after=None)
    assert "Answer from nothing." in saved.preview("What now?")["preview"]["text"]
    project = saved.ms.fetch_one(
        "INSERT INTO projects (project_id, user_id, name) "
        "VALUES (gen_random_uuid(), %s, 'lum1126') RETURNING project_id",
        (ME,),
    )["project_id"]
    saved.ms.execute(
        "UPDATE web_conversations SET project_id = %s WHERE conversation_id = %s::uuid",
        (project, saved.cid),
    )
    try:
        assert "Answer from nothing." not in saved.preview("What now?")["preview"]["text"]
    finally:
        saved.ms.execute("DELETE FROM projects WHERE project_id = %s", (project,))


def test_asking_a_saved_question_again_online(saved):
    first = saved.home_answer("I do not know.", after=None, question="How tall is a giraffe?")
    question = saved.detail()["messages"][0]["message_id"]
    made = saved.preview(question_message_id=question)["preview"]
    assert made["text"] == "How tall is a giraffe?"
    _Online.reply = "Five metres."
    saved.send(made, after=str(uuid.uuid4()), status=409)
    assert _Online.calls == []
    saved.send(made, after=first)
    shown = saved.detail()["messages"]
    assert [m["content"] for m in shown] == ["How tall is a giraffe?", "Five metres."]
    assert saved.row(first) is not None  # the answer from home is the other version


def test_a_question_asked_again_keeps_its_files(saved):
    first = saved.home_answer("It is on page 2.", after=None, question="Where is the fee?")
    asked = saved.detail()["messages"][0]["message_id"]
    saved.ms.execute(
        "INSERT INTO chat_attachments (id, user_id, conversation_id, message_id, kind, "
        "original_filename, stored_suffix, mime_type, size_bytes, status, text) VALUES "
        "(%s::uuid, %s, %s::uuid, %s::uuid, 'document', 'letter.txt', '.txt', "
        "'text/plain', 5, 'ready', 'The fee is due.')",
        (str(uuid.uuid4()), ME, saved.cid, asked),
    )
    try:
        # The first try breaks off, so the second one starts from the failed question.
        _Online.fail = RuntimeError("line down")
        made = saved.preview(question_message_id=asked)["preview"]
        assert "The fee is due." in made["text"]
        broken = saved.send(made, after=first)
        _Online.fail = None
        saved.send(made, after=broken)
        question = saved.detail()["messages"][0]
        assert question["message_id"] != asked
        assert [a["filename"] for a in question["attachments"]] == ["letter.txt"]
    finally:
        _Online.fail = None
        saved.ms.execute("DELETE FROM chat_attachments WHERE user_id = %s", (ME,))


def test_a_preview_of_a_chat_that_moved_on_is_not_sent(saved):
    made = saved.preview("Hello?")["preview"]  # before the chat has any message
    saved.home_answer("Hi.", after=None)
    saved.send(made, status=409)
    assert _Online.calls == []


def test_a_failed_send_is_repeated_in_the_same_place(saved):
    _Online.fail = RuntimeError("down")
    made = saved.preview("Hello?")["preview"]
    failed = saved.send(made)
    assert saved.row(failed)["status"] == "error"
    # Something may have been sent, so the record stays.
    assert saved.client.get(f"{CHAT}/sent/{saved.cid}/{failed}").status_code == 200
    _Online.fail = None
    saved.send(made, after=failed)
    shown = saved.detail()["messages"]
    assert [(m["role"], m["content"]) for m in shown] == [("user", "Hello?"), ("assistant", "ok")]
    saved.send(made, status=404)


def test_an_unreadable_label_list_keeps_the_chat_home(saved):
    answer = saved.ask("Hello?")
    saved.ms.execute(
        "UPDATE web_messages SET cleaned = '{\"v\": 9}'::jsonb WHERE message_id = %s::uuid",
        (answer,),
    )
    made = saved.preview("And now?")
    assert (made["state"], made["reason"]) == ("stays_home", "labels_unavailable")
    assert saved.detail()["messages"][-1]["route"]["hidden_items"] == 0


def test_somebody_elses_chat_is_not_found(saved):
    saved.ask("Hello?")
    saved.ms.execute(
        "UPDATE web_conversations SET user_id = 'bob' WHERE conversation_id = %s::uuid",
        (saved.cid,),
    )
    body = {"model": "claude", "conversation_id": saved.cid, "question": "x"}
    assert saved.client.post(CHAT, json=body).status_code == 404


def test_deleting_the_chat_ends_its_previews(saved):
    answer = saved.ask("Hello?")
    made = saved.preview("And now?")["preview"]
    assert saved.client.delete(f"/api/v1/conversations/{saved.cid}").status_code < 300
    saved.send(made, after=answer, status=404)
    assert len(_Online.calls) == 1 and saved.row(answer) is None


def test_the_names_the_household_knows(saved):
    def entry(name, kind, *, user=ME, scope="personal", aliases=(), staged=False, hidden=False):
        row = saved.ms.fetch_one(
            "INSERT INTO entities (name, entity_type, user_id, scope, aliases, is_staged, "
            "context_tags) VALUES (%s, %s, %s, %s, %s, %s, ARRAY['lum1126']) RETURNING entity_id",
            (name, kind, user, scope, list(aliases), staged),
        )
        return row["entity_id"]

    entry("Maria Lopez", "PERSON", aliases=["Mia"])
    entry("Blue Barn", "PLACE")
    entry("Boiler service", "CONCEPT")
    entry("Not Sure", "PERSON", staged=True)
    entry("Secret Friend", "PERSON", user="bob")
    entry("Shared Friend", "PERSON", user="bob", scope="shared")
    people, others = _REAL_HOUSEHOLD(USER)
    assert ("Maria Lopez", "Mia") in people and ("Shared Friend",) in people
    names = {n for group in people for n in group} | set(others)
    assert "Blue Barn" in names
    assert not names & {"Boiler service", "Not Sure", "Secret Friend"}


def test_the_members_health_choice(saved):
    url = "/api/v1/me/privacy-mode"
    question = "My blood pressure medication makes me dizzy, what can I ask the doctor?"
    assert saved.client.get(url).json()["health_online"] is False
    assert saved.preview(question)["reason"] == "health"
    assert saved.client.patch(url, json={"health_online": True}).json()["health_online"] is True
    made = saved.preview(question)["preview"]
    assert saved.client.patch(url, json={"user_restriction": "inherit"}).status_code == 200
    assert saved.client.get(url).json()["health_online"] is True
    assert saved.client.patch(url, json={"health_online": False}).status_code == 200
    resp = saved.client.post(f"{CHAT}/{made['id']}/send", json={"digest": made["digest"]})
    assert resp.status_code == 409 and _Online.calls == []
    assert saved.client.patch(url, json={}).status_code == 422
    assert saved.client.patch(url, json={"health_online": "yes"}).status_code == 422


def test_export_and_import_keep_what_was_sent(saved):
    from services import user_export

    saved.world.cleaner.known = [("PERSON", "Maria Lopez")]
    answer = saved.ask("Is Maria Lopez home?")
    row = json.loads(json.dumps(dict(saved.row(answer)), default=str))
    assert row["cleaned"]["items"][0]["value"] == "Maria Lopez"
    saved.ms.execute("DELETE FROM web_messages WHERE message_id = %s::uuid", (answer,))
    inserted = user_export._insert_rows_for_table(saved.ms, "web_messages", [row])
    assert inserted == (1, 0)
    assert saved.row(answer)["cleaned"] == row["cleaned"]


def test_a_cleaned_answer_links_the_names_it_knows(saved):
    entry = saved.ms.fetch_one(
        "INSERT INTO entities (name, entity_type, user_id, context_tags) "
        "VALUES ('Maria Lopez', 'PERSON', %s, ARRAY['lum1126']) RETURNING entity_id::text AS id",
        (ME,),
    )["id"]
    saved.world.cleaner.known = [("PERSON", "Maria Lopez")]
    answer = saved.ask("Is Maria Lopez home?", reply="[PERSON_1] is home.")
    links = [{"entity_id": entry, "text": "Maria Lopez"}]
    assert saved.row(answer)["entity_refs"] == links
    assert saved.detail()["messages"][-1]["entity_refs"] == links
