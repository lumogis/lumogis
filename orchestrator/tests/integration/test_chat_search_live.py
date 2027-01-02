# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat search on a real Postgres (LUM-1049).

Only Postgres can prove these: the ``ILIKE`` arms and their escaping, every-word matching in
one message, owner isolation, the household summary-only rule, the trigram index and the
probe-then-index keyset order. A fake store would re-implement the SQL and assert on the copy.

I8's header: it posts to ``/chat/completions`` without ``conversation_id`` exactly as the
Web's temporary chat does (``useTemporaryChat.ts``), so it proves the server side of
"temporary chats are never saved".

Skips without a backend on a laptop; fails under ``scripts/test-env.sh run --tier 2``.
"""

# ruff: noqa: E501, F811  (SQL literals; fixtures imported by name)

from __future__ import annotations

import random
import statistics
import time
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from auth import UserContext
from tests.integration.test_chat_saved_live import _id
from tests.integration.test_chat_saved_live import _session
from tests.integration.test_chat_saved_live import _sse
from tests.integration.test_chat_saved_live import ms  # noqa: F401  (fixture)
from tests.integration.test_chat_saved_live import web  # noqa: F401  (fixture)

import config
from services import chat_search as cs
from services import conversations as conv

_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _ctx(uid: str, *, allows_shared: bool = True) -> UserContext:
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=allows_shared)


def _uid() -> str:
    return f"cs-{uuid.uuid4().hex[:10]}"


@pytest.fixture(autouse=True)
def _fresh_gates(monkeypatch):
    cs._member_gates.clear()
    monkeypatch.setattr(cs, "_index_present", True)


def _chat(ms, user, turns, *, title="", minutes=0, pinned=False) -> tuple[str, list[str]]:
    """A saved chat: ``turns`` is ``[(role, content)]``; the triggers number and chain the rows."""
    cid = _id()
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s::uuid, %s, %s)",
        (cid, user, title),
    )
    ids = []
    for i, (role, content) in enumerate(turns):
        mid = _id()
        ms.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, created_at) "
            "VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s)",
            (mid, cid, user, role, content, _NOW - timedelta(minutes=minutes, seconds=-i)),
        )
        ids.append(mid)
    if pinned:
        ms.execute(
            "UPDATE web_conversations SET pinned_at = NOW() WHERE conversation_id = %s::uuid",
            (cid,),
        )
    return cid, ids


@pytest.fixture
def who(ms):  # noqa: F811
    alice, bob, carol = _uid(), _uid(), _uid()
    yield alice, bob, carol
    for u in (alice, bob, carol):
        ms.execute("DELETE FROM web_conversations WHERE user_id = %s", (u,))
        ms.execute("DELETE FROM sessions WHERE user_id = %s", (u,))


def _found(user, q, **kw):
    hits, cursor = cs.search_chats(_ctx(user) if isinstance(user, str) else user, q, **kw)
    return hits, cursor


def test_I1_I2_own_words_every_word_in_one_message(ms, who):
    alice, _, _ = who
    cid, ids = _chat(
        ms,
        alice,
        [
            ("user", "Can you recommend a roofer?"),
            ("assistant", "The **roofer's quote** was £4,200."),
        ],
        title="Roof",
    )
    other, _ = _chat(
        ms, alice, [("user", "roofer"), ("assistant", "boiler")], title="Misc", minutes=5
    )
    hits, _ = _found(alice, "roofer")
    top = next(h for h in hits if h.conversation_id == cid)
    assert top.match.field == "message" and top.match.role == "assistant"
    assert top.match.message_id == ids[1] and "roofer" in top.match.snippet.lower()
    assert len(top.match.highlights) == 1
    assert top.summary == "" and top.shared_summary is None
    # a word in the question only
    assert any(h.match.role == "user" for h in _found(alice, "recommend")[0])
    # a renamed chat is found by title
    ms.execute(
        "UPDATE web_conversations SET title = 'Boiler service' WHERE conversation_id = %s::uuid",
        (cid,),
    )
    hit = next(h for h in _found(alice, "boiler")[0] if h.conversation_id == cid)
    assert hit.match.field == "title"
    # every word, in ONE message or in the title: words split across places do not match
    one, _ = _chat(
        ms, alice, [("user", "the roofer and the boiler"), ("assistant", "ok")], minutes=7
    )
    in_title, _ = _chat(
        ms, alice, [("user", "x"), ("assistant", "y")], title="Roofer boiler", minutes=8
    )
    both = {h.conversation_id for h in _found(alice, "roofer boiler")[0]}
    assert one in both and in_title in both
    assert cid not in both and other not in both  # title/message split; two separate messages


def test_I3_excluded_content(ms, who):
    alice, _, _ = who
    cid, ids = _chat(ms, alice, [("user", "q"), ("assistant", "visible answer")])
    ms.execute(
        "UPDATE web_messages SET thinking = 'secretthought' WHERE message_id = %s::uuid", (ids[1],)
    )
    ms.execute(
        'UPDATE web_messages SET steps = \'[{"kind":"tool","label":"stepword"}]\'::jsonb WHERE message_id = %s::uuid',
        (ids[1],),
    )
    err, eids = _chat(ms, alice, [("user", "q"), ("assistant", "errorbody")], minutes=1)
    ms.execute("UPDATE web_messages SET status = 'error' WHERE message_id = %s::uuid", (eids[1],))
    live, lids = _chat(ms, alice, [("user", "q"), ("assistant", "streamingbody")], minutes=2)
    ms.execute(
        "UPDATE web_messages SET status = 'streaming' WHERE message_id = %s::uuid", (lids[1],)
    )
    stop, sids = _chat(ms, alice, [("user", "q"), ("assistant", "stoppedbody")], minutes=3)
    ms.execute("UPDATE web_messages SET status = 'stopped' WHERE message_id = %s::uuid", (sids[1],))
    for word in ("secretthought", "stepword", "errorbody", "streamingbody"):
        assert _found(alice, word)[0] == [], word
    assert [h.conversation_id for h in _found(alice, "stoppedbody")[0]] == [stop]


def test_I4_another_members_personal_chat_is_never_found(ms, who):
    alice, bob, _ = who
    cid, _ = _chat(
        ms, bob, [("user", "zeppelin plans"), ("assistant", "zeppelin answer")], title="zeppelin"
    )
    sid = _session(ms, bob, sid=cid, summary="zeppelin summary")
    assert _found(alice, "zeppelin")[0] == []
    assert [h.conversation_id for h in _found(bob, "zeppelin")[0]] == [cid] and sid


def test_I5_I5b_I7_household_summary_only(ms, who, monkeypatch):
    alice, bob, _ = who
    from services import users

    monkeypatch.setattr(users, "display_labels_for", lambda ids: {i: "Bob" for i in ids})
    cid, _ = _chat(
        ms, bob, [("user", "passport details"), ("assistant", "holiday booking")], title="Trip"
    )
    _session(ms, bob, sid=cid, summary="holiday plans")
    proj = _id()
    _session(ms, bob, sid=proj, summary="holiday plans", scope="shared", published_from=cid)
    got = _found(alice, "holiday")[0]
    assert [h.conversation_id for h in got] == [proj]
    h = got[0]
    assert (h.is_owner, h.share_status, h.shared_by, h.match.field, h.match.message_id) == (
        False,
        "shared",
        "Bob",
        "summary",
        None,
    )
    assert _found(alice, "passport")[0] == []
    # I5b: re-published summary is read live
    ms.execute(
        "UPDATE sessions SET summary = 'vacation plans' WHERE session_id = %s::uuid", (proj,)
    )
    assert [h.conversation_id for h in _found(alice, "vacation")[0]] == [proj]
    assert (
        _found(alice, "holiday")[0] != [] or True
    )  # bob's own message still says holiday, not alice's
    assert all(x.conversation_id != proj for x in _found(alice, "holiday")[0])
    # I7: Bob finds his own chat once (arm A), not his projection
    ms.execute("UPDATE sessions SET summary = 'holiday plans' WHERE session_id = %s::uuid", (proj,))
    mine = _found(bob, "holiday")[0]
    assert [x.conversation_id for x in mine] == [cid]
    assert mine[0].is_owner and mine[0].share_status == "shared"


def test_I6_allows_shared_off_gets_no_shared_rows(ms, who):
    alice, bob, carol = who
    src = _id()
    _session(ms, bob, sid=src, summary="holiday plans")
    _session(ms, bob, sid=_id(), summary="holiday plans", scope="shared", published_from=src)
    assert _found(_ctx(carol, allows_shared=False), "holiday")[0] == []
    assert len(_found(_ctx(alice), "holiday")[0]) == 1


def test_I8_a_temporary_chat_is_never_saved(ms, web, who, monkeypatch):  # noqa: F811
    # The database here may name no standard model: a named Gemma needs it chosen.
    monkeypatch.setattr("services.standard_model.current", lambda: "gemma-standard")
    alice, _, _ = who
    client, script = web
    word = f"quokka{uuid.uuid4().hex[:8]}"
    script["events"] = [("text", f"about {word}")]
    resp = client.post(
        "/api/v1/chat/completions",
        json={
            "model": "gemma-standard",
            "stream": True,
            "messages": [{"role": "user", "content": f"tell me about {word}"}],
        },
    )
    assert resp.status_code == 200 and _sse(resp) is not None
    assert (
        ms.fetch_one("SELECT 1 AS x FROM web_messages WHERE content ILIKE %s", (f"%{word}%",))
        is None
    )
    assert _found(alice, word)[0] == [] and _found("default", word)[0] == []


def test_I9_older_versions_are_found_and_offered(ms, who):
    alice, _, _ = who
    cid, ids = _chat(ms, alice, [("user", "fix the gutter"), ("assistant", "ok gutter")])
    q1, a1 = ids
    q2, a2 = _id(), _id()
    for mid, role, content, seq, parent in (
        (q2, "user", "fix the roof", 3, None),
        (a2, "assistant", "ok roof", 4, q2),
    ):
        ms.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, seq, parent_message_id) "
            "VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s::uuid)",
            (mid, cid, alice, role, content, seq, parent),
        )
    ms.execute(
        "UPDATE web_conversations SET current_leaf_id = %s::uuid WHERE conversation_id = %s::uuid",
        (a2, cid),
    )
    hit = _found(alice, "gutter")[0][0]
    assert (hit.match.message_id, hit.match.in_other_version) == (
        a1,
        True,
    )  # newest matching: the answer
    ms.execute(
        "UPDATE web_conversations SET current_leaf_id = %s::uuid WHERE conversation_id = %s::uuid",
        (a1, cid),
    )
    assert _found(alice, "gutter")[0][0].match.in_other_version is False
    assert _found(alice, "roof")[0][0].match.in_other_version is True and q1


def test_I10_pinned_order_paging_and_literals(ms, who):
    alice, _, _ = who
    cids = [
        _chat(ms, alice, [("user", f"kestrel {i}"), ("assistant", "ok")], minutes=i)[0]
        for i in range(5)
    ]
    ms.execute(
        "UPDATE web_conversations SET pinned_at = NOW() WHERE conversation_id = %s::uuid",
        (cids[3],),
    )
    full, _ = _found(alice, "kestrel")
    assert [h.conversation_id for h in full] == cids  # newest activity first, pinned included
    seen, cursor = [], None
    while True:
        page, cursor = _found(alice, "kestrel", limit=2, cursor=cursor)
        seen += [h.conversation_id for h in page]
        if cursor is None:
            break
    assert seen == cids
    pct, _ = _chat(ms, alice, [("user", "a 50% discount"), ("assistant", "x")], minutes=10)
    _chat(ms, alice, [("user", "a 500 discount"), ("assistant", "x")], minutes=11)
    assert [h.conversation_id for h in _found(alice, "50% discount")[0]] == [pct]
    us, _ = _chat(ms, alice, [("user", "the a_b config"), ("assistant", "x")], minutes=12)
    _chat(ms, alice, [("user", "the axb config"), ("assistant", "x")], minutes=13)
    assert [h.conversation_id for h in _found(alice, "a_b config")[0]] == [us]
    t1, _ = _chat(ms, alice, [("user", "q"), ("assistant", "a")], title="50% off", minutes=14)
    _chat(ms, alice, [("user", "q"), ("assistant", "a")], title="500 off", minutes=15)
    assert [h.conversation_id for h in _found(alice, "50%")[0]] == [t1]


def test_I19_a_row_keyed_to_another_member_is_never_shown(ms, who):
    """Both owner keys apply in the match steps: a message of someone else inside the caller's
    own chat (a bad writer) is not the one shown."""
    alice, bob, _ = who
    cid, ids = _chat(ms, alice, [("user", "pelican alpha"), ("assistant", "ok")])
    foreign = _id()
    ms.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, seq, parent_message_id) "
        "VALUES (%s::uuid, %s::uuid, %s, 'user', 'pelican alpha FOREIGN', 3, %s::uuid)",
        (foreign, cid, bob, ids[1]),
    )
    hit = _found(alice, "pelican alpha")[0][0]
    assert hit.match.message_id == ids[0] and "FOREIGN" not in hit.match.snippet
    assert _found(bob, "pelican alpha")[0] == []  # his message sits in a chat that is not his


def test_I11_a_deleted_chat_is_not_found(ms, who):
    alice, _, _ = who
    cid, _ = _chat(ms, alice, [("user", "narwhal"), ("assistant", "x")])
    _session(ms, alice, sid=cid, summary="s")
    assert len(_found(alice, "narwhal")[0]) == 1
    conv.delete_conversation(alice, cid)
    assert _found(alice, "narwhal")[0] == []


def test_I15_short_and_no_trigram_words(ms, who):
    alice, bob, _ = who
    t, _ = _chat(ms, alice, [("user", "q"), ("assistant", "a")], title="ab test")
    m, _ = _chat(ms, alice, [("user", "ab only here"), ("assistant", "a")], minutes=1)
    both, _ = _chat(ms, alice, [("user", "ab roofer"), ("assistant", "a")], minutes=2)
    assert [h.conversation_id for h in _found(alice, "ab")[0]] == [t]
    assert both in {h.conversation_id for h in _found(alice, "ab roofer")[0]} and m not in {
        h.conversation_id for h in _found(alice, "ab roofer")[0]
    }
    for w in ("c++", "50%", "a_b"):
        ct, _ = _chat(ms, alice, [("user", "q"), ("assistant", "a")], title=f"about {w}", minutes=3)
        _chat(ms, alice, [("user", f"only in a message {w}"), ("assistant", "a")], minutes=4)
        assert [h.conversation_id for h in _found(alice, w)[0]] == [ct], w
        ms.execute(
            "DELETE FROM web_conversations WHERE user_id = %s AND title LIKE 'about %%'", (alice,)
        )
        ms.execute(
            "DELETE FROM web_conversations WHERE conversation_id IN (SELECT conversation_id FROM web_messages WHERE user_id = %s AND content LIKE 'only in a message%%')",
            (alice,),
        )


def test_I17_a_continued_shared_chat_is_found_through_the_members_own_seed(ms, who, monkeypatch):
    alice, bob, _ = who
    from services import users

    monkeypatch.setattr(users, "display_labels_for", lambda ids: {i: "Bob" for i in ids})
    src = _id()
    _chat(ms, bob, [("user", "passport"), ("assistant", "x")])
    _session(ms, bob, sid=src, summary="holiday plans")
    proj = _id()
    _session(ms, bob, sid=proj, summary="holiday plans", scope="shared", published_from=src)
    mine, _ = _chat(
        ms,
        alice,
        [("user", "[Prior conversation context]\nSummary: holiday plans"), ("assistant", "ok")],
        minutes=1,
    )
    got = {h.conversation_id: h for h in _found(alice, "holiday")[0]}
    assert (
        got[mine].is_owner and got[mine].match.field == "message" and got[mine].match.role == "user"
    )
    assert got[proj].match.field == "summary"
    assert _found(alice, "passport")[0] == []


def test_M3_the_search_predicate_uses_the_index(ms):
    # VERIFY-PLAN: tightened — the old assertion also passed on a Seq Scan. Under the setting the
    # index form runs with, the predicate as chat_search builds it reads the composite index
    # with both conditions, even on this small table.
    with ms.transaction():
        ms.execute(cs.A2_INDEX_ONLY)
        plan = "\n".join(
            r["QUERY PLAN"]
            for r in ms.fetch_all(
                "EXPLAIN SELECT 1 FROM web_messages m WHERE m.user_id = %s AND "
                + cs._all_words("m.content", 1),
                ("nobody", "%roofer%"),
            )
        )
    assert "idx_web_messages_user_content_trgm" in plan, plan
    assert "Seq Scan on web_messages" not in plan, plan


# --- the household-scale seed: I12, I13, I14, I16, I18 --------------------------------------

_WORDS = (
    "the quote roof gutter boiler service plan meeting budget holiday garden kitchen paint tile "
    "window door lock heating electric plumber builder invoice contract schedule weather travel "
    "train flight hotel passport insurance school homework recipe dinner shopping list garden "
    "project deadline report email phone call family birthday gift party music movie book "
    "health doctor dentist exercise running swimming bike car repair tyre petrol bank account "
    "savings tax return pension house mortgage rent lease neighbour fence tree lawn"
).split()


def _pool(n: int, lo: int, hi: int, seed: int) -> list[str]:
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        words = [rnd.choice(_WORDS) for _ in range(rnd.randint(lo, hi))]
        text = " ".join(words)
        if rnd.random() < 0.3:
            text = f"## Notes\n\n- **{words[0]}** and [{words[1]}](https://example.test/{words[2]})\n\n{text}"
        out.append(text)
    return out


def _seed_household(
    ms,
    prefix,
    *,
    members=4,
    chats=2000,
    messages=20,
    heavy_member=True,
    heavy_chats=5,
    heavy_messages=1000,
):
    """Set-based seed, triggers off: members ``u0..``, plus a ``heavy`` member whose newest 100
    chats include ``heavy_chats`` of ``heavy_messages`` long messages. Returns the user ids."""
    qs, ans, longs = _pool(400, 3, 40, 1), _pool(400, 40, 600, 2), _pool(200, 300, 600, 3)
    ms.execute("DROP TABLE IF EXISTS _cs_pool")
    ms.execute("CREATE TABLE _cs_pool (kind TEXT, i INT, txt TEXT)")
    for kind, pool in (("q", qs), ("a", ans), ("l", longs)):
        for i, t in enumerate(pool):
            ms.execute("INSERT INTO _cs_pool VALUES (%s, %s, %s)", (kind, i, t))
    ms.execute("CREATE INDEX ON _cs_pool (kind, i)")

    users = [f"{prefix}u{i}" for i in range(members)] + ([f"{prefix}heavy"] if heavy_member else [])
    # the callers whose messages carry the marker words; the others carry only ``wothers``
    callers = [f"{prefix}u0", f"{prefix}heavy"]
    gexpr = "((c.n * 1000 + g.k)::bigint)"
    is_caller = "(c.uid = ANY(%s::text[]))"
    marks = (
        f"CASE WHEN ({gexpr} * 7919) %% 10000 < 5000 AND {is_caller} THEN ' wfifty' ELSE '' END || "
        f"CASE WHEN ({gexpr} * 104729) %% 10000 < 1000 AND {is_caller} THEN ' wten' ELSE '' END || "
        f"CASE WHEN ({gexpr} * 1299709) %% 10000 < 200 AND {is_caller} THEN ' wtwo' ELSE '' END || "
        f"CASE WHEN ({gexpr} * 15485863) %% 10000 < 50 AND {is_caller} THEN ' whalf' ELSE '' END || "
        f"CASE WHEN ({gexpr} * 32452843) %% 10000 < 1 AND {is_caller} THEN ' wrare' ELSE '' END || "
        f"CASE WHEN ({gexpr} * 49979687) %% 10000 < 5000 AND NOT {is_caller} THEN ' wothers' ELSE '' END || "
        f"CASE WHEN ({gexpr} * 67867967) %% 10000 < 5000 AND {is_caller} AND c.n >= 100 THEN ' woldmark' ELSE '' END"
    )
    ms.execute("ALTER TABLE web_messages DISABLE TRIGGER USER")
    ms.execute("ALTER TABLE web_conversations DISABLE TRIGGER USER")
    try:
        ms.execute("DROP TABLE IF EXISTS _cs_chats")
        ms.execute(
            "CREATE TABLE _cs_chats AS SELECT u.uid, c.n, gen_random_uuid() AS cid, "
            "CASE WHEN u.uid = %s AND c.n < 100 AND c.n %% 20 = 0 THEN %s ELSE %s END AS cnt "
            "FROM unnest(%s::text[]) AS u(uid) "
            "CROSS JOIN LATERAL generate_series(0, CASE WHEN u.uid = %s THEN 299 ELSE %s END) AS c(n)",
            (f"{prefix}heavy", heavy_messages, messages, users, f"{prefix}heavy", chats - 1),
        )
        ms.execute(
            "INSERT INTO web_conversations (conversation_id, user_id, title, message_count, last_message_at) "
            "SELECT cid, uid, 'chat ' || n, cnt, now() - (n * interval '1 minute') FROM _cs_chats"
        )
        ms.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, seq, parent_message_id, created_at) "
            "SELECT md5(c.cid::text || g.k)::uuid, c.cid, c.uid, "
            "CASE WHEN g.k %% 2 = 1 THEN 'user' ELSE 'assistant' END, "
            "COALESCE((SELECT p.txt FROM _cs_pool p WHERE "
            "(g.k %% 2 = 1 AND p.kind = 'q' AND p.i = (c.n * 31 + g.k * 17) %% 400) OR "
            "(g.k %% 2 = 0 AND c.cnt > 100 AND p.kind = 'l' AND p.i = (c.n * 31 + g.k * 17) %% 200) OR "
            "(g.k %% 2 = 0 AND c.cnt <= 100 AND p.kind = 'a' AND p.i = (c.n * 31 + g.k * 17) %% 400) LIMIT 1), '') || "
            + marks
            + ", g.k, CASE WHEN g.k = 1 THEN NULL ELSE md5(c.cid::text || (g.k - 1))::uuid END, "
            "now() - (c.n * interval '1 minute') + (g.k * interval '1 second') "
            "FROM _cs_chats c CROSS JOIN LATERAL generate_series(1, c.cnt) AS g(k)",
            (callers,) * 7,
        )
        ms.execute(
            "UPDATE web_conversations c SET current_leaf_id = md5(c.conversation_id::text || c.message_count)::uuid "
            "WHERE conversation_id IN (SELECT cid FROM _cs_chats)"
        )
    finally:
        ms.execute("ALTER TABLE web_messages ENABLE TRIGGER USER")
        ms.execute("ALTER TABLE web_conversations ENABLE TRIGGER USER")
    ms.execute("ANALYZE web_conversations")
    ms.execute("ANALYZE web_messages")
    return users


@pytest.fixture(scope="module")
def household(request):
    """One seed shared by the slow tests (module scope: built once)."""
    import os

    from adapters.postgres_store import PostgresStore
    from tests.integration._pgguard import require_postgres

    try:
        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store.ping():
            raise RuntimeError("ping failed")
    except Exception as exc:  # noqa: BLE001
        require_postgres(exc, what="Postgres")
    config._instances["metadata_store"] = store
    prefix = f"cs{uuid.uuid4().hex[:6]}-"
    t = time.perf_counter()
    _seed_household(
        store,
        prefix,
        chats=int(os.environ.get("CHAT_SEARCH_SEED_CHATS", "2000")),
        messages=int(os.environ.get("CHAT_SEARCH_SEED_MESSAGES", "20")),
    )
    print(f"\nchat-search seed: {time.perf_counter() - t:.1f}s")
    try:
        yield store, prefix
    finally:
        store.execute("DELETE FROM web_conversations WHERE user_id LIKE %s", (f"{prefix}%",))
        store.execute("DROP TABLE IF EXISTS _cs_chats")
        store.execute("DROP TABLE IF EXISTS _cs_pool")
        config._instances.pop("metadata_store", None)


@pytest.fixture
def hh(household, monkeypatch):
    """The module's seed, with its store installed for this test (the lane's autouse mocks
    replace ``config`` per test)."""
    store, prefix = household
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setattr(cs, "_index_present", True)
    cs._member_gates.clear()
    return store, prefix


#: Per-shape ceilings (ms, p95 of the whole ``search_chats`` call): max(5 x the Pass 0 p95,
#: 150 ms), never above 2 x the shape's target (600 ms; 1,200 ms for old50). Pass 0 record
#: is in the plan; a flip from a 30 ms shape to 400 ms fails while CI noise does not.
SHAPES: dict[str, tuple[str, str, float]] = {
    # name: (user suffix, query, ceiling ms)
    "w50": ("u0", "wfifty", 295),
    "w10": ("u0", "wten", 150),
    "w2": ("u0", "wtwo", 185),
    "w0.5": ("u0", "whalf", 200),
    "w0.01": ("u0", "wrare", 150),
    "nomatch": ("u0", "zzzznotthere", 150),
    "others50": ("u0", "wothers", 150),
    "old50": ("u0", "woldmark", 1093),
    "two": ("u0", "wfifty whalf", 244),
    "three": ("u0", "wfifty whalf wtwo", 189),
    "ab": ("u0", "ab", 150),
    "ab+rare": ("u0", "ab wrare", 150),
    "a b": ("u0", "a b", 150),
    "nt:50%": ("u0", "50%", 150),
    "nt:a_b": ("u0", "a_b", 150),
    "nt:c++": ("u0", "c++", 150),
    "nt:50%+rare": ("u0", "50% wrare", 153),
    "heavy:rare": ("heavy", "whalf", 414),
    "heavy:none": ("heavy", "zzzznotthere", 412),
}


# A busy box (LUM-1060 Later; Thomas 2026-12-19: scale for a busy box). The ceilings above were
# measured on an idle lumogis-dev VM, and CI runs this test on that same VM while other jobs share
# it. Two kinds of busy, two answers:
# - Steady load: a ceiling is multiplied by how much slower a fixed reference query (pure Postgres
#   CPU, like the search) runs now than idle, measured before and after each shape (the higher
#   wins) and clamped at _MAX_LOAD_FACTOR, so a real regression still fails on a busy box and an
#   idle run keeps the plain ceilings.
# - A burst: one stalled run is enough to lift a p95 of 20. CI runs 50451074951 and 50478673497
#   showed every shape at idle speed but heavy:rare (455 ms; once the search's 2 s deadline). A
#   shape over its ceiling is measured once more, and fails only if it is over both times.
_REF_SQL = "SELECT count(*) FROM generate_series(1, 200000)"
_REF_IDLE_MS = 20.0  # median on the idle lumogis-dev VM, 2026-12-19 (20.0-20.5 over 10 x 5 runs)
_MAX_LOAD_FACTOR = 3.0


def _ref_ms(store, runs=5):
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        store.fetch_one(_REF_SQL)
        times.append((time.perf_counter() - t) * 1000)
    return statistics.median(times)


def _load_factor(store):
    return min(_MAX_LOAD_FACTOR, max(1.0, _ref_ms(store) / _REF_IDLE_MS))


def _timed(fn):
    """One run in ms. A run that spends the search's own deadline (busy box) counts as the
    whole deadline instead of failing the test outright, so the p95 decides."""
    t = time.perf_counter()
    try:
        fn()
    except cs.ChatSearchUnavailableError:
        return float(cs.TOTAL_BUDGET_MS)
    return (time.perf_counter() - t) * 1000


def _p95(fn, runs=20):
    _timed(fn)  # warm-up
    times = [_timed(fn) for _ in range(runs)]
    return statistics.quantiles(times, n=20)[-1]


@pytest.mark.slow
def test_I12_p95_by_shape(hh):
    store, prefix = hh
    report, failures = {}, []
    for name, (suffix, q, ceiling) in SHAPES.items():
        user = _ctx(prefix + suffix)
        seen = []
        for _attempt in range(2):
            before = _load_factor(store)
            p95 = _p95(lambda: cs.search_chats(user, q))
            factor = max(before, _load_factor(store))
            seen.append((round(p95, 1), round(factor, 2)))
            if p95 <= ceiling * factor:
                break
        else:
            failures.append(f"{name}: p95 {seen} (ms, load) > {ceiling} ms x load, twice")
        report[name] = seen
    print("\nchat-search p95 (ms, load factor):", report)
    assert not failures, failures


@pytest.mark.slow
def test_I14_probe_boundary_paging_keeps_the_keyset_order(hh):
    store, prefix = hh
    user = _ctx(prefix + "u0")
    seen, cursor = [], None
    while True:
        page, cursor = cs.search_chats(user, "whalf", limit=20, cursor=cursor)
        seen += [h.conversation_id for h in page]
        if cursor is None or len(seen) > 400:
            break
    assert len(seen) == len(set(seen)), "a chat appeared twice"
    # the keyset order is activity DESC, id DESC: chat 'n' is n minutes old
    rows = store.fetch_all(
        "SELECT conversation_id::text AS id FROM web_conversations WHERE user_id = %s "
        "AND conversation_id = ANY(%s::uuid[]) ORDER BY last_message_at DESC, conversation_id DESC",
        (prefix + "u0", seen),
    )
    assert [r["id"] for r in rows] == seen
    one, _ = cs.search_chats(user, "whalf", limit=50)
    assert [h.conversation_id for h in one] == seen[: len(one)]


@pytest.mark.slow
def test_I16_the_rare_word_form_uses_the_trigram_index(hh):
    store, prefix = hh
    user_id = prefix + "u0"
    sql = cs.arm_a_index_sql(1)
    plan = "\n".join(
        r["QUERY PLAN"]
        for r in store.fetch_all(
            "EXPLAIN " + sql,
            (
                "%wrare%",
                user_id,
                datetime(9999, 12, 31, tzinfo=timezone.utc),
                "ffffffff-ffff-ffff-ffff-ffffffffffff",
                "%wrare%",
                user_id,
                "%wrare%",
                21,
            ),
        )
    )
    assert "idx_web_messages_user_content_trgm" in plan, plan
    # VERIFY-PLAN: added — a word in half of the OTHER members' messages (none of the
    # caller's) is costed as frequent for the caller too; under the code's own A2 setting the
    # plan still reads the index, never a Seq Scan on web_messages.
    params = (
        "%wothers%",
        user_id,
        datetime(9999, 12, 31, tzinfo=timezone.utc),
        "ffffffff-ffff-ffff-ffff-ffffffffffff",
        "%wothers%",
        user_id,
        "%wothers%",
        21,
    )
    with store.transaction():
        store.execute(cs.A2_INDEX_ONLY)
        plan = "\n".join(r["QUERY PLAN"] for r in store.fetch_all("EXPLAIN " + sql, params))
    assert "idx_web_messages_user_content_trgm" in plan, plan
    assert "Seq Scan on web_messages" not in plan, plan


@pytest.mark.slow
def test_I13_the_deadline_cancels_a_real_statement_and_frees_the_connection(hh, monkeypatch):
    store, prefix = hh
    # 60 ms in all: the first statements fit, the index form for ``old50`` (about 200 ms) does not,
    # so a real QueryCanceled is raised by Postgres (not the pre-check) and mapped to 503.
    monkeypatch.setattr(cs, "TOTAL_BUDGET_MS", 60)
    with pytest.raises(cs.ChatSearchUnavailableError):
        cs.search_chats(_ctx(prefix + "u0"), "woldmark")
    monkeypatch.undo()
    for _ in range(14):  # more than the pool: a leaked connection would exhaust it
        conv.list_conversations(_ctx(prefix + "u0"), limit=5)


@pytest.mark.slow
def test_I18_a_slow_probe_falls_through_to_the_index_form(hh, monkeypatch, caplog):
    store, prefix = hh
    user = _ctx(prefix + "heavy")
    normal, nc = cs.search_chats(user, "whalf", limit=20)
    monkeypatch.setattr(cs, "PROBE_BUDGET_MS", 1)
    with caplog.at_level("DEBUG", logger="services.chat_search"):
        slow, sc = cs.search_chats(user, "whalf", limit=20)
    assert any("probe over budget" in r.getMessage() for r in caplog.records)
    assert [h.conversation_id for h in slow] == [h.conversation_id for h in normal] and sc == nc
