# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The agent's readers and tools, and the brief, on a real Postgres and Qdrant (LUM-1201).

Only Postgres can prove the SQL (one row per email and its shared copy, hidden senders, the
note filters) and the isolation between two members; documents are read back and searched for
dates through the real Qdrant adapter. The model is scripted and the embedder a stub with one fixed vector.

Skips without a backend on a laptop; fails under ``scripts/test-env.sh run --tier 2``.
"""

# ruff: noqa: E501, F811  (SQL literals; fixtures imported by name)

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from datetime import date
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from services.morning_brief import build_brief
from services.online_activity import member_timezone
from services.tools import run_tool
from services.triage_surfacing import list_needs_you_email
from tests._agent_fakes import ScriptedModel
from tests._agent_fakes import says
from tests.integration.test_chat_saved_live import ms  # noqa: F401  (fixture)
from tests.integration.test_document_search_live import House
from tests.integration.test_document_search_live import qdrant  # noqa: F401  (fixture)
from visibility import visible_qdrant_filter

from services import captures
from services import day_facts

ZONE = ZoneInfo("Australia/Brisbane")
NOW = datetime.now(timezone.utc)


def _script():
    """The measuring script, loaded by path."""
    path = Path(__file__).resolve().parents[3] / "scripts" / "eval" / "agent_brief_eval.py"
    spec = importlib.util.spec_from_file_location("agent_brief_eval_live", path)
    module = importlib.util.module_from_spec(spec)
    before = list(sys.path)
    sys.path.insert(0, str(path.parent))
    spec.loader.exec_module(module)
    sys.path[:] = before
    return module


class Home(House):
    """Anna and Ben, with documents (:class:`House`), notes and email."""

    def user(self, uid, *, role="user", allows_shared=True):
        self.pg.execute(
            "INSERT INTO users (id, email, password_hash, role, allows_shared) "
            "VALUES (%s, %s, 'x', %s, %s)",
            (uid, f"{uid}@example.invalid", role, allows_shared),
        )

    def note(self, owner, title, text, *, in_chat=True, tags=None, pinned=False, days=0) -> str:
        row = self.pg.fetch_one(
            "INSERT INTO captures (user_id, title, text, in_chat, tags, pinned_at, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, CASE WHEN %s THEN now() END, "
            "now() - make_interval(days => %s)) RETURNING id",
            (owner, title, text, in_chat, tags, pinned, days),
        )
        return str(row["id"])

    def mail(
        self, owner, subject, *, body="", scope="personal", published_from=None,
        hidden=False, needs_you=True, hours=1, sender="School Office",
    ) -> str:  # fmt: skip
        signal_id = str(uuid.uuid4())
        self.pg.execute(
            "INSERT INTO signals (signal_id, user_id, source_id, title, url, from_addr, "
            "from_display, scope, published_from, sender_hidden, importance_score, created_at) "
            "VALUES (%s::uuid, %s, '__system__', %s, %s, 'office@school.example', %s, %s, "
            "%s::uuid, %s, %s, now() - make_interval(hours => %s))",
            (
                signal_id,
                owner,
                subject,
                f"imap://s/1/{signal_id}",
                sender,
                scope,
                published_from,
                hidden,
                0.9 if needs_you else 0.1,
                hours,
            ),
        )
        if body:
            self.pg.execute(
                "INSERT INTO email_body_text (signal_id, user_id, text) VALUES (%s::uuid, %s, %s)",
                (signal_id, owner, body),
            )
        return signal_id

    def from_mail(self, owner, name, filed_from, *, texts, scope="personal", **kwargs):
        """A document with the path and rows of one Lumogis filed from mail."""
        key = uuid.uuid4().hex[:8]
        doc = {"key": key, "name": name, "filed_from": filed_from}
        path = _script()._filed_from_mail(self.pg, owner, doc, len(texts))
        return self.doc(owner, name, texts=texts, path=path, scope=scope, **kwargs)

    def paperless(self, owner, name, *, texts, kind="document", share=False):
        """A document from paperless-ngx, and with ``share`` its household copy."""
        source, external = str(uuid.uuid4()), uuid.uuid4().hex[:8]
        path = f"paperless://{source}/documents/{external}"
        self.pg.execute(
            "INSERT INTO sources (id, user_id, name, source_type, url) "
            "VALUES (%s::uuid, %s, 'Paperless', 'paperless', %s)",
            (source, owner, f"http://paperless/{source}"),
        )
        self.pg.execute(
            "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
            "content_hash, logical_path) VALUES (%s, %s::uuid, %s, %s, 'h', %s)",
            (owner, source, kind, external, path),
        )
        mine, _ = self.doc(owner, name, texts=texts, path=path, display_name=name)
        if not share:
            return mine
        copy, _ = self.doc(
            owner, name, texts=texts, path=path, display_name=name,
            scope="shared", published_from=mine,
        )  # fmt: skip
        return copy

    def cleanup(self):
        both = [self.anna, self.ben]
        for table in ("captures", "signals", "sources"):
            self.pg.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (both,))
        self.pg.execute("DELETE FROM action_log WHERE user_id = ANY(%s)", (both,))
        super().cleanup()
        self.pg.execute("DELETE FROM users WHERE id = ANY(%s)", (both,))


@pytest.fixture
def home(ms, qdrant, monkeypatch):
    h = Home(ms, qdrant)
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", h.root)
    h.user(h.anna)
    h.user(h.ben)
    yield h
    h.cleanup()


def _tool(home, who, name, **args):
    return json.loads(run_tool(name, args, user_id=who, surface="agent"))


def _titles(out):
    return [i["title"] for i in out["items"]]


def _private_items_only(home):
    home.pg.execute("UPDATE users SET allows_shared = false WHERE id = %s", (home.anna,))


def _since(days=7):
    return NOW.astimezone(ZONE) - timedelta(days=days)


# ── email ─────────────────────────────────────────────────────────────────────


def test_waiting_email_is_one_row_for_an_original_and_its_copy(home):
    original = home.mail(home.anna, "Excursion form", hours=3)
    home.mail(home.anna, "Excursion form", scope="shared", published_from=original, hours=3)
    newer = home.mail(home.anna, "Fees due", hours=1)
    home.mail(home.anna, "Newsletter", needs_you=False)
    home.mail(home.anna, "Hidden sender", hidden=True)

    rows = list_needs_you_email(home.anna, limit=5)

    assert [str(r["signal_id"]) for r in rows] == [newer, original]
    assert [str(r["signal_id"]) for r in list_needs_you_email(home.anna, limit=1)] == [newer]
    found = day_facts.waiting_email(home.anna, zone=ZONE)
    assert [f.ref for f in found] == [newer, original]
    assert found[0].text == "From School Office" and str(NOW.astimezone(ZONE).year) in found[0].when


def test_waiting_email_raises_when_it_cannot_look(home, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("database")

    monkeypatch.setattr(home.pg, "fetch_all", broken)
    with pytest.raises(RuntimeError):
        list_needs_you_email(home.anna, limit=5)


# ── notes ─────────────────────────────────────────────────────────────────────


def test_recent_notes_are_the_members_newest_edits_that_the_ai_may_use(home):
    home.note(home.anna, "Pinned long ago", "old", pinned=True, days=30)
    home.note(home.anna, "Yesterday", "a", days=1, tags=["house"])
    home.note(home.anna, "Today", "b")
    home.note(home.anna, "Pinned this week", "c", pinned=True, days=3)
    home.note(home.anna, "Not for the AI", "d", in_chat=False)
    home.note(home.anna, "From a brief", "e", tags=["morning-brief", "x"])
    home.note(home.ben, "Ben's", "f")

    found = day_facts.recent_notes(home.anna, since=_since(), exclude_tag="morning-brief")

    assert [f.title for f in found] == ["Today", "Yesterday", "Pinned this week"]
    assert found[0].text == "b"
    # Without the new options the list is as it was: pinned first.
    items, total = captures.list_captures(
        home.pg, user_id=home.anna, scope="personal", limit=10, offset=0
    )
    assert total == 6 and [i.title for i in items[:2]] == ["Pinned this week", "Pinned long ago"]


def test_a_note_is_found_by_one_of_several_words(home):
    both = home.note(home.anna, "Car", "registration renewal is in the drawer", days=9)
    one = home.note(home.anna, "Papers", "registration", days=1)
    home.note(home.anna, "Off", "registration", in_chat=False)
    home.note(home.anna, "Brief", "registration", tags=["morning-brief"])
    home.note(home.ben, "Ben", "registration")

    out = _tool(home, home.anna, "find_notes", query="car registration renewal")

    assert [i["ref"] for i in out["items"]] == [both, one]


def test_a_note_out_of_chat_or_of_another_member_cannot_be_read(home):
    off = home.note(home.anna, "Off", "private words", in_chat=False)
    theirs = home.note(home.ben, "Ben's", "private words")
    mine = home.note(home.anna, "Mine", "the key is under the mat")

    for note_id in (off, theirs, str(uuid.uuid4())):
        assert _tool(home, home.anna, "read_note", note_id=note_id) == {"error": "not_found"}
    [item] = _tool(home, home.anna, "read_note", note_id=mine)["items"]
    assert item["text"] == "the key is under the mat"


# ── documents ─────────────────────────────────────────────────────────────────


def test_documents_follow_the_members_own_view(home):
    mine, _ = home.doc(home.anna, "Water bill.pdf", texts=["Amount 80 dollars."])
    theirs, _ = home.doc(home.ben, "Water diary.pdf", texts=["Ben's private water diary."])
    source, path = home.doc(home.ben, "Water rules.pdf", texts=["House water rules."])
    shared, _ = home.doc(
        home.ben, "Water rules.pdf", texts=["House water rules."],
        scope="shared", published_from=source, path=path,
    )  # fmt: skip

    out = _tool(home, home.anna, "find_documents", query="water")
    assert {int(i["ref"]) for i in out["items"]} == {mine, shared}

    for document_id in (theirs, source):
        args = {"document_id": str(document_id), "looking_for": "water"}
        assert _tool(home, home.anna, "read_document", **args) == {"error": "not_found"}
    out = _tool(home, home.anna, "read_document", document_id=str(shared), looking_for="rules")
    assert out["items"][0]["text"] == "House water rules." and out["opened"] is True


def test_a_member_limited_to_private_items_gets_no_shared_document(home):
    source, path = home.doc(home.ben, "Water rules.pdf", texts=["House water rules."])
    shared, _ = home.doc(
        home.ben, "Water rules.pdf", texts=["House water rules."],
        scope="shared", published_from=source, path=path,
    )  # fmt: skip
    home.pg.execute("UPDATE users SET allows_shared = FALSE WHERE id = %s", (home.anna,))

    assert _tool(home, home.anna, "find_documents", query="water")["items"] == []
    args = {"document_id": str(shared), "looking_for": "rules"}
    assert _tool(home, home.anna, "read_document", **args) == {"error": "not_found"}


# ── what is due ───────────────────────────────────────────────────────────────

TODAY = date(2026, 12, 23)


def _due(who, **kwargs):
    kwargs.setdefault("today", TODAY)
    return day_facts.due_soon(who, **kwargs)


def _by_title(found):
    return {f.title: f.day for f in found}


def test_find_text_is_a_substring_with_its_case_inside_what_is_visible(home):
    home.doc(home.anna, "Mine.pdf", texts=["Pay by 29 December 2026."])
    home.doc(home.ben, "Ben's.pdf", texts=["Ben pays by 29 December 2026."])

    def found(needle):
        points = home.vs.find_text(
            "documents", [needle], filter=visible_qdrant_filter(day_facts.member_context(home.anna))
        )
        return [p["text"] for p in points if p["file_path"].startswith(home.root)]

    assert found("ecember 20") == ["Pay by 29 December 2026."]
    assert found("december") == []
    # A text index would turn the substring into a word match.
    assert "text" not in home.vs._client.get_collection("documents").payload_schema


def test_due_soon_takes_today_to_day_seven(home):
    _private_items_only(home)
    for offset in (-1, 0, 7, 8):
        day = TODAY + timedelta(days=offset)
        home.doc(
            home.anna, f"d{offset}.pdf", texts=[f"Due {day:%d.%m.%Y}."], display_name=f"d{offset}"
        )

    found = _due(home.anna)

    assert _by_title(found) == {"d0": TODAY, "d7": date(2026, 12, 30)}
    [first, _] = found
    assert (first.kind, first.text, first.when) == ("document", "", "")
    assert "23.12.2026" in first.passage


def test_letters_dated_today_do_not_push_out_a_later_bill(home):
    _private_items_only(home)
    for i in range(7):
        home.doc(home.anna, f"l{i}.pdf", texts=["Letter of 23.12.2026."], age_s=i)
    bill, _ = home.doc(
        home.anna, "Bill.pdf", texts=["Letter of 23.12.2026.", "Pay by 29 December 2026."], age_s=99
    )

    found = _due(home.anna)

    assert len(found) == 6
    # Two of today, then the later day; two dates of one document are one item.
    assert [f.ref for f in found].index(str(bill)) == 2
    assert [f.ref for f in found].count(str(bill)) == 1
    assert found[2].day is None  # two days are named: the passage shows both
    assert "23.12.2026" in found[2].passage and "29 December 2026" in found[2].passage


def test_due_documents_follow_the_members_view_and_leave_mail_out(home):
    due = ["Pay by 29 December 2026."]
    mine, path = home.doc(home.anna, "Own.pdf", texts=due)
    home.doc(home.anna, "Own.pdf", texts=due, path=path, scope="shared", published_from=mine)
    scanned = home.paperless(home.ben, "Scanned", texts=due, share=True)
    home.paperless(home.ben, "Mail body", texts=due, kind="email", share=True)
    home.paperless(home.anna, "Own mail body", texts=due, kind="email")
    home.from_mail(home.anna, "Attachment.pdf", "attachment", texts=due)
    home.from_mail(home.anna, "Mailed.pdf", "mail_body", texts=due)
    home.doc(home.anna, "No row.pdf", texts=due, path=f"paperless://{uuid.uuid4()}/documents/1")
    home.doc(home.ben, "Ben's private.pdf", texts=due)

    refs = [int(f.ref) for f in _due(home.anna, limit=50) if f.kind == "document"]

    assert sorted(r for r in refs if r in (mine, scanned)) == sorted([mine, scanned])
    # Other tests' shared documents may be in the database; none of these may be.
    theirs = home.pg.fetch_all(
        "SELECT id FROM file_index WHERE user_id = ANY(%s)", ([home.anna, home.ben],)
    )
    assert sorted(set(refs) & {r["id"] for r in theirs}) == sorted([mine, scanned])
    assert len(refs) == len(set(refs))


def test_a_private_member_gets_no_shared_due_document(home):
    _private_items_only(home)
    home.paperless(home.ben, "Scanned", texts=["Pay by 29 December 2026."], share=True)
    assert _due(home.anna) == []


def test_due_dates_are_found_across_the_year_end(home):
    _private_items_only(home)
    for i, written in enumerate(("2.1.2027", "02/01/2027", "2027-01-02")):
        home.doc(home.anna, f"y{i}.pdf", texts=[f"Due {written}."], display_name=f"y{i}")

    found = _due(home.anna, today=date(2026, 12, 28))

    assert _by_title(found) == dict.fromkeys(("y0", "y1", "y2"), date(2027, 1, 2))


def test_due_notes_are_the_members_own_in_chat_of_any_age(home):
    _private_items_only(home)
    old = home.note(home.anna, "Rego", "due 29.12.2026", days=400)
    titled = home.note(home.anna, "Party 29 DEC 2026", "bring cake")
    umlaut = home.note(home.anna, "Zahnarzt", "am 3. MÄRZ 2027")
    home.note(home.anna, "Off", "29.12.2026", in_chat=False)
    home.note(home.anna, "Brief", "29.12.2026", tags=["morning-brief"])
    home.note(home.ben, "Ben's", "29.12.2026")

    found = _due(home.anna, exclude_tag="morning-brief")

    assert sorted(f.ref for f in found) == sorted([old, titled])
    assert {f.kind for f in found} == {"note"} and {f.day for f in found} == {date(2026, 12, 29)}
    assert [f.ref for f in _due(home.anna, today=date(2027, 3, 1))] == [umlaut]


def test_any_text_keeps_own_notes_that_hold_one_of_the_strings(home):
    title = home.note(home.anna, "DEC plans", "cake")
    text = home.note(home.anna, "Rego", "due 29.12.2026")
    home.note(home.anna, "Other", "nothing")
    home.note(home.anna, "Off", "dec", in_chat=False)
    home.note(home.ben, "dec", "29.12.2026")

    items, total = captures.list_captures(
        home.pg, user_id=home.anna, scope="personal", limit=10, offset=0,
        in_chat_only=True, any_text=["dec", ".12."],
    )  # fmt: skip

    # OR-ed inside one bracket: the other member and the note out of chat stay out.
    assert total == 2 and sorted(i.id for i in items) == sorted([title, text])


# ── the whole run ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", ["user", "admin"])
def test_a_brief_sees_nothing_private_of_another_member(home, monkeypatch, role):
    home.pg.execute("UPDATE users SET role = %s WHERE id = %s", (role, home.anna))
    soon = (NOW.astimezone(ZONE) + timedelta(days=3)).date().isoformat()
    home.note(home.anna, "Anna's list", "buy zinc")
    home.note(home.ben, "PRIVATE-BEN note", f"PRIVATE-BEN zinc {soon}")
    home.mail(home.anna, "Anna's zinc order")
    home.mail(home.ben, "PRIVATE-BEN zinc mail", body="PRIVATE-BEN")
    original = home.mail(home.ben, "Shared zinc roster", body="PRIVATE-BEN body")
    home.mail(home.ben, "Shared zinc roster", scope="shared", published_from=original)
    home.doc(home.ben, "PRIVATE-BEN zinc.pdf", texts=[f"PRIVATE-BEN {soon}"])
    plan = [f"The shared zinc plan, due {soon}."]
    source, path = home.doc(home.ben, "Zinc plan.pdf", texts=plan)
    home.doc(
        home.ben, "Zinc plan.pdf", texts=plan, scope="shared", published_from=source, path=path
    )
    home.doc(home.anna, "Zinc guide.pdf", texts=["UNDATED zinc words, every second Friday."])
    mailed = [f"MAILED zinc: pay by {soon}."]
    home.from_mail(home.anna, "Zinc invoice.pdf", "attachment", texts=mailed)
    home.from_mail(home.anna, "Zinc demand.pdf", "mail_body", texts=mailed)
    home.mail(home.anna, "MAILED zinc subject", body="MAILED zinc words")
    model = ScriptedModel(
        writing=[says('{"lines": [{"text": "Zinc", "source": "s1"}], "suggestions": []}')]
    ).install(monkeypatch)

    out = build_brief(home.anna, model="house", now=NOW, zone=ZONE)

    assert out.status == "ready" and out.error is None and out.gaps == ()
    [request] = model.requests
    sent = json.dumps(request["messages"])
    assert "PRIVATE-BEN" not in sent and "UNDATED" not in sent
    # No email reaches the model: not waiting mail, not what Lumogis filed from mail.
    for unwanted in ("MAILED", "Shared zinc roster", "Anna's zinc order"):
        assert unwanted not in sent
    for expected in ("The shared zinc plan", "buy zinc"):
        assert expected in sent


def test_the_measuring_scripts_zone_is_the_members_saved_zone(home):
    _script()._save_zone(home.anna, "Australia/Brisbane")
    try:
        assert member_timezone(home.anna) == (ZONE, "saved")
    finally:
        home.pg.execute("DELETE FROM notification_user_settings WHERE user_id = %s", (home.anna,))


def test_an_empty_home_is_empty(home, monkeypatch):
    _private_items_only(home)
    model = ScriptedModel().install(monkeypatch)
    out = build_brief(home.anna, model="house", now=NOW, zone=ZONE)
    assert (out.status, out.error) == ("empty", None) and not model.requests
