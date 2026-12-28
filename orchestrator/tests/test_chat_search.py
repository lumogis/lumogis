# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Pure and fake-store tests of chat search (LUM-1049). The SQL itself is proven on real
Postgres in ``integration/test_chat_search_live.py``."""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from datetime import timezone

import pytest
from auth import UserContext

import config
from services import chat_search as cs


def _user(uid: str = "alice") -> UserContext:
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)


# --- U1 / U1b / U2 ---------------------------------------------------------


def test_U1_search_words_rules():
    assert cs.search_words(" roof\x00er  quote ") == ["roofer", "quote"]
    assert cs.search_words("Roof roof ROOF") == ["Roof"]
    assert cs.search_words("ab") == ["ab"]
    for bad in (" a ", "\x00\x00"):
        with pytest.raises(cs.QueryTooShortError):
            cs.search_words(bad)
    with pytest.raises(cs.TooManyWordsError):
        cs.search_words("a1 b2 c3 d4 e5 f6 g7 h8 i9")
    assert len(cs.search_words("a1 b2 c3 d4 e5 f6 g7 h8 A1")) == 8


def test_U1b_has_trigram():
    for w in ("roof", "abc", "x123", "Straße", "日本語"):
        assert cs.has_trigram(w), w
    for w in ("ab", "50%", "a_b", "c++", "e.g.", "I/O", "ab-cd", "...", "£4"):
        assert not cs.has_trigram(w), w


def test_U2_predicates_carry_no_word_text_and_patterns_escape():
    from services.sql_like import escape_like

    assert [f"%{escape_like(w)}%" for w in ("50%", "a_b", "c\\d")] == [
        "%50\\%%",
        "%a\\_b%",
        "%c\\\\d%",
    ]
    frag = cs._all_words("m.content", 3)
    assert frag.count("ILIKE %s ESCAPE '\\'") == 3 and frag.count("m.content") == 3
    sql = cs.arm_a_index_sql(3) + cs.arm_a_probe_sql(3)
    assert "50%" not in sql


# --- U3 / U4 / U5 / U6 / U7 ------------------------------------------------


def test_U3_plain_text_removes_markdown():
    md = (
        "# Roof\n\n**Quote** from [the roofer](https://x.example/r) — `£4,200`\n\n"
        "- [ ] call back\n\n| a | b |\n|---|---|\n| 1 | 2 |"
    )
    assert cs.plain_text(md) == "Roof Quote from the roofer — £4,200 call back a b 1 2"
    assert cs.plain_text("```py\nx = 1\n```") == "x = 1"
    assert cs.plain_text("**open")  # unbalanced: no raise, not empty


@pytest.mark.parametrize(
    "text",
    ["*" * 1_000_000, "[" * 1_000_000, "_a" * 500_000, "[x](" * 200_000, "| " * 500_000],
)
def test_U3b_adversarial_input_is_linear(text):
    t = time.perf_counter()
    cs.excerpt(text, ["zz"])
    assert time.perf_counter() - t < 2


def test_U4_excerpt_window(monkeypatch):
    seen = []
    real = cs.plain_text
    monkeypatch.setattr(cs, "plain_text", lambda s: (seen.append(len(s)), real(s))[1])
    text = ("lorem ipsum dolor " * 84) + "roofer " + ("sit amet consectetur " * 80)
    snippet, spans = cs.excerpt(text, ["roofer"])
    assert len(snippet) <= cs.SNIPPET_CHARS + 2
    assert snippet.startswith("…") and snippet.endswith("…")
    assert "roofer" in snippet and len(spans) == 1
    a, b = spans[0]
    assert snippet[a:b] == "roofer"
    assert snippet[1] != " " and snippet[-2] != " "
    assert max(seen) <= cs.RAW_WINDOW_CHARS


def test_U4b_anchor_is_the_longest_word():
    filler = "a b c " * 60
    text = f"{filler}the roofer quote"
    snippet, spans = cs.excerpt(text, ["a", "roofer"])
    assert "roofer" in snippet
    assert {snippet[a:b].lower() for a, b in spans} == {"roofer"}
    s2, sp2 = cs.excerpt("find ab here", ["ab"])
    assert [s2[a:b] for a, b in sp2] == ["ab"]


def test_U5_highlights_are_code_points_and_merge():
    assert cs.excerpt("👍 Roofer said ROOF", ["roof"]) == (
        "👍 Roofer said ROOF",
        [(2, 6), (14, 18)],
    )
    assert cs.excerpt("👍 Roofer said ROOF", ["roof", "roofer"])[1] == [(2, 8), (14, 18)]
    assert cs.excerpt("aabb", ["aa", "bb"])[1] == [(0, 4)]  # adjacent spans merge


def test_U6_unicode_case():
    assert cs.excerpt("Die Straße ist lang", ["STRASSE"]) == ("Die Straße ist lang", [])
    snippet, spans = cs.excerpt("Die Straße ist lang", ["straße"])
    assert len(spans) == 1
    snippet, spans = cs.excerpt("İstanbul", ["istanbul"])
    assert all(0 <= a < b <= len(snippet) for a, b in spans)


def test_U7_word_only_in_a_link_target():
    assert cs.excerpt("See [the quote](https://roofer.example)", ["roofer"]) == (
        "See the quote",
        [],
    )


def test_U9_title_snippet():
    snippet, spans = cs.excerpt("Boiler service", ["boiler"])
    assert snippet == "Boiler service" and spans == [(0, 6)]


# --- U8 -------------------------------------------------------------------


def test_U8_choose_match():
    def row(mid, parent, seq):
        return {"message_id": mid, "parent_message_id": parent, "seq": seq}

    tree = [row("q1", None, 1), row("a1", "q1", 2), row("q1b", None, 3), row("a1b", "q1b", 4)]
    assert cs.choose_match(tree, "a1b", {"a1"}) == ("a1", True)
    assert cs.choose_match(tree, "a1b", {"a1", "a1b"}) == ("a1b", False)
    assert cs.choose_match(tree, "a1b", {"q1", "a1b"}) == ("a1b", False)
    assert cs.choose_match(tree, "a1b", set()) is None
    assert cs.choose_match(tree, None, {"a1", "a1b"}) == ("a1b", False)


# --- fake store ------------------------------------------------------------


class QueryCanceled(Exception):  # named like psycopg2's; the service matches the name
    pass


class FakeStore:
    def __init__(self, script=None):
        self.script = script or (lambda sql, params: [])
        self.log: list[tuple[str, tuple | None]] = []
        self.depth = 0
        self.max_depth = 0

    @contextmanager
    def transaction(self):
        self.depth += 1
        self.max_depth = max(self.max_depth, self.depth)
        self.log.append(("<begin>", (self.depth,)))
        try:
            yield self
        finally:
            self.depth -= 1

    def execute(self, sql, params=None):
        self.log.append((sql, params))

    def fetch_all(self, sql, params=None):
        self.log.append((sql, params))
        return self.script(sql, params)

    def statements(self):
        return [s for s, _ in self.log if not s.startswith("<") and not s.startswith("SET LOCAL")]


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(cs, "_index_present", True)
    for g in (cs._global_gate,):
        assert g._value == cs.MAX_CONCURRENT
    cs._member_gates.clear()
    yield
    config._instances.pop("metadata_store", None)


def _install(store):
    config._instances["metadata_store"] = store
    return store


NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _arm_a_row(cid=None, *, title_hit=False, msg_hit=False, leaf=None, minutes=0):
    cid = cid or str(uuid.uuid4())
    return {
        "session_id": cid,
        "wc_title": "A chat",
        "message_count": 2,
        "updated_at": NOW,
        "pinned_at": None,
        "current_leaf_id": leaf,
        "activity": NOW.replace(minute=minutes),
        "scope": "personal",
        "user_id": "alice",
        "summary": "",
        "has_session": False,
        "title_hit": title_hit,
        "msg_hit": msg_hit,
    }


# --- U10 deadline ----------------------------------------------------------


def test_U10_every_statement_is_preceded_by_a_falling_timeout(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(cs.time, "monotonic", lambda: clock[0])

    def script(sql, params):
        clock[0] += 0.4  # each statement "takes" 400 ms
        return []

    store = _install(FakeStore(script))
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    cs.search_chats(_user(), "roofer")
    # VERIFY-PLAN: updated to match implementation — A2 also sets enable_seqscan (not a timeout)
    timeouts = [
        int(s.rsplit("= ", 1)[1])
        for s, _ in store.log
        if s.startswith("SET LOCAL statement_timeout")
    ]
    assert timeouts and timeouts[0] <= cs.PROBE_BUDGET_MS  # the probe's own, smaller share
    assert timeouts[1:] == sorted(timeouts[1:], reverse=True)
    assert all(t <= cs.TOTAL_BUDGET_MS for t in timeouts)


def test_U10_over_budget_raises_without_running_the_step(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(cs.time, "monotonic", lambda: clock[0])

    def script(sql, params):
        clock[0] += (cs.TOTAL_BUDGET_MS - 20) / 1000  # leaves under 50 ms
        return []

    store = _install(FakeStore(script))
    with pytest.raises(cs.ChatSearchUnavailableError):
        cs.search_chats(_user(), "ab")  # titles only: arm A, then arm B has no budget left
    assert len(store.statements()) == 1


def test_U10_a_query_canceled_is_unavailable_and_the_word_is_never_logged(caplog):
    calls = []

    def script(sql, params):
        calls.append(sql)
        if len(calls) == 2:
            raise QueryCanceled("canceling statement")
        return []

    _install(FakeStore(script))
    with caplog.at_level(logging.DEBUG), pytest.raises(cs.ChatSearchUnavailableError):
        cs.search_chats(_user(), "zebrafinch")
    assert "QueryCanceled" in caplog.text and "zebrafinch" not in caplog.text


# --- U10b gates ------------------------------------------------------------


def test_U10b_global_gate_busy():
    store = _install(FakeStore())
    held = [cs._global_gate.acquire() for _ in range(cs.MAX_CONCURRENT)]
    try:
        t = time.perf_counter()
        with pytest.raises(cs.ChatSearchBusyError):
            cs.search_chats(_user(), "roofer")
        assert 0.3 < time.perf_counter() - t < 1.5
    finally:
        for _ in held:
            cs._global_gate.release()
    assert store.log == []


def test_U10b_one_search_per_member_and_release_on_every_path(monkeypatch):
    store = _install(FakeStore())
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    gate = cs._member_gate("alice")
    gate.acquire()
    with pytest.raises(cs.ChatSearchBusyError):
        cs.search_chats(_user("alice"), "roofer")
    cs.search_chats(_user("bob"), "roofer")  # another member is not blocked
    gate.release()

    # success, store error and a row-handling bug all leave both gates free
    def boom(sql, params):
        raise RuntimeError("boom")

    store.script = boom
    with pytest.raises(cs.ChatSearchUnavailableError):
        cs.search_chats(_user("alice"), "roofer")
    store.script = lambda sql, params: (
        [_arm_a_row(title_hit=True)]
        if "web_conversations wc" in sql and "LATERAL" not in sql
        else []
    )
    for _ in range(2):
        try:
            cs.search_chats(_user("alice"), "ab")
        except Exception:  # noqa: BLE001
            pass
    assert cs._global_gate._value == cs.MAX_CONCURRENT
    assert cs._member_gate("alice").acquire(timeout=0)
    cs._member_gate("alice").release()


def test_U10c_a_row_bug_is_not_unavailable(monkeypatch):
    cid = str(uuid.uuid4())
    row = _arm_a_row(cid, msg_hit=True)
    del row["current_leaf_id"]

    def script(sql, params):
        if "LATERAL" in sql:
            return [row]
        if "SELECT m.conversation_id, m.message_id" in sql:
            return [{"conversation_id": cid, "message_id": str(uuid.uuid4())}]
        if "FROM web_messages" in sql and "ANY" in sql:
            return []
        return []

    store = _install(FakeStore(script))
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    monkeypatch.setattr(
        cs._conv,
        "chat_rows_for",
        lambda ms, uid, ids: [
            {"conversation_id": cid, "message_id": "x", "parent_message_id": None, "seq": 1}
        ],
    )
    with pytest.raises(KeyError):
        cs.search_chats(_user(), "roofer")
    assert store.depth == 0


# --- U12 probe then index ---------------------------------------------------


def _is_probe(sql):
    return "LATERAL" in sql


def _is_a2(sql):
    return "FROM web_conversations wc" in sql and "LATERAL" not in sql


def test_U12a_a_probe_that_fills_the_page_needs_no_index_step(monkeypatch):
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    rows = [_arm_a_row(title_hit=True, minutes=m) for m in range(5)]
    store = _install(FakeStore(lambda sql, p: rows if _is_probe(sql) else []))
    cs.search_chats(_user(), "roofer", limit=3)  # fetch = 4 <= 5 hits
    assert not any(_is_a2(s) for s in store.statements())


def test_U12bc_probe_then_index_bounded_by_the_last_probed_chat(monkeypatch):
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    probed = [_arm_a_row(minutes=59 - i % 59, title_hit=(i < 3)) for i in range(cs.PROBE_CHATS)]
    seen = {}

    def script(sql, params):
        if _is_probe(sql):
            return probed
        if _is_a2(sql):
            seen["params"] = params
        return []

    _install(FakeStore(script))
    cs.search_chats(_user(), "roofer", limit=20)
    last = probed[-1]
    assert (
        seen["params"][1:3] == (last["activity"], last["session_id"])
        or last["activity"] in seen["params"]
    )
    assert seen["params"][-1] == 21 - 3  # LIMIT fetch - hits

    # fewer than PROBE_CHATS probed: the member has no older chats, no index step
    store = _install(FakeStore(lambda sql, p: probed[:10] if _is_probe(sql) else []))
    cs.search_chats(_user(), "roofer", limit=20)
    assert not any(_is_a2(s) for s in store.statements())


@pytest.mark.parametrize("q", ["ab", "50%", "c++ a_b"])
def test_U12d_no_trigram_word_never_searches_messages(q, monkeypatch):
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    store = _install(FakeStore())
    cs.search_chats(_user(), q)
    stmts = store.statements()
    assert stmts and not any("m.content" in s or "LATERAL" in s for s in stmts)


def test_U12e_a_cancelled_probe_falls_through_to_the_index_form(monkeypatch):
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    seen = {}

    def script(sql, params):
        if _is_probe(sql):
            raise QueryCanceled("probe too slow")
        if _is_a2(sql):
            seen["params"] = params
        return []

    store = _install(FakeStore(script))
    cs.search_chats(_user(), "roofer", limit=20)
    assert seen["params"][2:4] == (cs._conv._CURSOR_TOP[0], cs._conv._CURSOR_TOP[1])
    assert seen["params"][-1] == 21
    assert store.max_depth == 2  # the probe ran in a nested transaction (a SAVEPOINT)


def test_U12f_the_index_form_runs_with_seqscans_off_then_resets(monkeypatch):
    # VERIFY-PLAN: added — a word frequent in other members' messages made the planner
    # seq-scan every member's messages in A2 (1.45 s at 170,900 messages).
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    probed = [_arm_a_row(minutes=i % 60) for i in range(cs.PROBE_CHATS)]
    store = _install(FakeStore(lambda sql, p: probed if _is_probe(sql) else []))
    cs.search_chats(_user(), "roofer")
    log = [s for s, _ in store.log]
    i = next(k for k, s in enumerate(log) if _is_a2(s))
    assert log[i - 1] == cs.A2_INDEX_ONLY
    assert log[i + 1] == cs.A2_PLAN_RESET
    assert log.count(cs.A2_INDEX_ONLY) == 1 and log.count(cs.A2_PLAN_RESET) == 1


def test_U11_a_message_that_vanished_falls_back_to_the_title(monkeypatch):
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    row = _arm_a_row(msg_hit=True, title_hit=False)
    _install(FakeStore(lambda sql, p: [row] if _is_probe(sql) else []))
    results, _ = cs.search_chats(_user(), "roofer")
    assert len(results) == 1
    m = results[0].match
    assert m.field == "title" and m.message_id is None
    assert results[0].summary == "" and results[0].shared_summary is None


def test_U9b_title_spans_are_offsets_into_the_raw_title(monkeypatch):
    monkeypatch.setattr(cs._conv, "_fetch_shared_session_ids", lambda u: set())
    row = _arm_a_row(title_hit=True)
    row["wc_title"] = "Fix `pg_dump` flags"
    _install(FakeStore(lambda sql, p: [row] if "FROM web_conversations wc" in sql else []))
    (hit,), _ = cs.search_chats(_user(), "pg_dump")
    m = hit.match
    assert m.field == "title" and m.snippet == "Fix `pg_dump` flags"
    assert [m.snippet[h.start : h.end] for h in m.highlights] == ["pg_dump"]


def test_word_start_marks_only_at_the_start_of_a_word():
    text = "proof of the roof and roofer"
    snippet, spans = cs.excerpt(text, ["roof"], word_start=True)
    assert [snippet[a:b] for a, b in spans] == ["roof", "roof"]
    assert [a for a, _ in spans] == [text.index("the roof") + 4, text.index("roofer")]
    # The default is unchanged: it still marks inside "proof".
    _, plain_spans = cs.excerpt(text, ["roof"])
    assert len(plain_spans) == 3


def test_word_start_anchor_skips_mid_word_hits():
    text = "proof " * 120 + "the roof leaks"
    snippet, _ = cs.excerpt(text, ["roof"], word_start=True)
    assert "the roof leaks" in snippet
    without, _ = cs.excerpt(text, ["roof"])
    assert "the roof leaks" not in without  # the anchor landed in the first "proof"


def test_passage_excerpt_returns_models():
    from models.api_v1 import TextSpan

    assert cs.passage_excerpt("the garage roof", ["roof"]) == (
        "the garage roof",
        [TextSpan(start=11, end=15)],
    )
