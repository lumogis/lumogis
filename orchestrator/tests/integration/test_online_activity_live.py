# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What went online on real Postgres (LUM-1038): the SQL, not the arithmetic.

The route record (``audit_log`` ``chat_route`` rows from ``routing.record_route``) and the
saved answers (``begin_turn`` / ``finish_turn`` / ``fork_conversation``) are written by the
real code paths; ``executed_at`` of a route row is set by a test-only INSERT because the
writer stamps ``NOW()``. Owner keying, the window edges in two zones, the fork dedupe, a
failed attempt, a Retry and the audit exclusion are proven here. The unit tests in
``tests/test_online_activity.py`` cover the rest.

Skips, like the rest of this lane, when no Postgres is reachable
(``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` makes that fatal in CI).
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from auth import UserContext
from tests.integration._pgguard import require_postgres

import config
from services import conversations as conv
from services import online_activity as oa
from services import routing

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
TOKYO = ZoneInfo("Asia/Tokyo")


def _connect():
    from adapters.postgres_store import PostgresStore

    store = PostgresStore(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )
    if not store.ping():
        raise RuntimeError("postgres ping failed")
    store.fetch_one("SELECT route_kept_local_seen FROM web_messages LIMIT 1")
    store.fetch_one("SELECT applied_at FROM schema_migrations LIMIT 1")
    return store


@pytest.fixture
def ms(monkeypatch):
    try:
        store = _connect()
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres (migration 099 applied)")
    monkeypatch.setitem(config._instances, "metadata_store", store)
    return store


class World:
    """Two members, their route rows and chats; everything it wrote is removed afterwards."""

    def __init__(self, ms, monkeypatch):
        self.ms = ms
        self.monkeypatch = monkeypatch
        self.a = f"oa-a-{uuid.uuid4().hex[:8]}"
        self.b = f"oa-b-{uuid.uuid4().hex[:8]}"
        self.chats: list[str] = []
        self.started = datetime.now(UTC) - timedelta(seconds=5)
        # Side reads are not under test here: keep them off the config files and the network.
        monkeypatch.setattr(
            "services.task_models.resolve_task_model", lambda task, user_id=None: "gemma-standard"
        )
        monkeypatch.setattr("services.routing.path_of", lambda m, cache: "local")
        monkeypatch.setattr(config, "get_model_config", lambda name: {"tools": False})

    # -- the route record -------------------------------------------------------
    def route_row(self, user, at, *, path="cloud", model="claude", surface="web", counts=None):
        captured = []
        self.monkeypatch.setattr(
            "actions.audit.write_audit", lambda entry, *a, **k: captured.append(entry)
        )
        routing.record_route(
            routing.RouteDecision(
                requested="auto",
                auto=True,
                model=model,
                path=path,
                reasons=(),
                member_choice=False,
                counts=counts or {"typed": 1},
            ),
            user_id=user,
            surface=surface,
        )
        entry = captured[0]
        # Test-only shim: the writer stamps NOW(); the window tests need chosen times.
        self.ms.execute(
            "INSERT INTO audit_log (user_id, action_name, connector, mode, input_summary, "
            "result_summary, executed_at) VALUES (%s, %s, %s, %s, %s, '', %s)",
            (user, entry.action_name, entry.connector, entry.mode, entry.input_summary, at),
        )

    # -- saved answers, through the real turn path -------------------------------
    def decision(self, path="cloud", model="claude", kept_local_sent=False):
        return routing.RouteDecision(
            requested="claude",
            auto=False,
            model=model,
            path=path,
            reasons=(),
            member_choice=True,
            counts={"typed": 1},
            kept_local_sent=kept_local_sent,
        )

    def turn(self, user, cid=None, *, after=None, replaces=None, route=None, model="claude"):
        cid = cid or str(uuid.uuid4())
        if cid not in self.chats:
            self.chats.append(cid)
        ids = conv.begin_turn(
            user_id=user,
            conversation_id=cid,
            user_message_id=str(uuid.uuid4()),
            after_message_id=after,
            question="a question",
            seed=[],
            model=model,
            replaces_message_id=replaces,
            route=route if route is not None else self.decision(model=model),
        )
        return cid, ids

    def answer(self, user, cid, ids, content="an answer", status="complete"):
        conv.finish_turn(
            user_id=user,
            conversation_id=cid,
            assistant_message_id=ids.assistant_message_id,
            content=content,
            status=status,
        )

    def drop_chat(self, cid):
        self.ms.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (cid,))
        self.ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))

    def cleanup(self):
        for cid in self.chats:
            self.drop_chat(cid)
        self.ms.execute("DELETE FROM audit_log WHERE user_id = ANY(%s)", ([self.a, self.b],))
        # The dev admin's rows this run wrote (the audit-list test reads as "default").
        self.ms.execute(
            "DELETE FROM audit_log WHERE user_id = 'default' AND action_name = 'chat_route' "
            "AND executed_at >= %s",
            (self.started,),
        )


@pytest.fixture
def world(ms, monkeypatch):
    w = World(ms, monkeypatch)
    yield w
    w.cleanup()


def _week0(user, **kw):
    return oa.member_week(user, 0, browser_tz="UTC", **kw)


def _now():
    return datetime.now(UTC)


@pytest.mark.parametrize(
    ("scopes", "counts"),
    [(["capture:write"], False), (["browser:read"], False), (["mcp:read"], True), (None, True)],
    ids=["phone-key", "browser-key", "read-key", "old-key-without-scopes"],
)
def test_a_device_key_is_not_a_connected_app(world, scopes, counts):
    token_id = uuid.uuid4().hex
    world.ms.execute(
        "INSERT INTO mcp_tokens (id, user_id, token_prefix, token_hash, label, scopes, "
        "last_used_at) VALUES (%s, %s, %s, %s, 'test', %s, NOW())",
        (token_id, world.a, f"oa{token_id[:14]}", "x" * 64, scopes),
    )
    try:
        assert (_week0(world.a).connected_app_last_used_at is not None) is counts
    finally:
        world.ms.execute("DELETE FROM mcp_tokens WHERE id = %s", (token_id,))


def test_member_sees_only_own_rows_and_chats(world):
    now = _now()
    world.route_row(world.a, now)
    world.route_row(world.a, now, model="chatgpt")
    world.route_row(world.b, now)
    ca, ids_a = world.turn(world.a)
    world.answer(world.a, ca, ids_a)
    cb, ids_b = world.turn(world.b)
    world.answer(world.b, cb, ids_b)

    mine = _week0(world.a)
    theirs = _week0(world.b)
    assert mine.online_questions == 2 and theirs.online_questions == 1
    assert [c.conversation_id for c in mine.chats] == [ca]
    assert [c.conversation_id for c in theirs.chats] == [cb]


@pytest.mark.parametrize("tz", [BERLIN, TOKYO])
def test_week_window_excludes_rows_outside(world, tz):
    # A fixed "now" in the middle of a week; rows sit at the edges in this zone.
    now = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    start0, _ = oa.week_bounds(tz, 0, now=now)  # this Monday 00:00 local
    world.route_row(world.a, start0 - timedelta(minutes=1))  # last Sunday 23:59 local
    world.route_row(world.a, start0)  # this Monday 00:00 local
    last = oa.member_counts(world.a, 1, tz=tz, now=now)
    this = oa.member_counts(world.a, 0, tz=tz, now=now)
    assert (last, this) == ((1, 0, 0), (1, 0, 0))


def test_deleted_chat_moves_to_other_online(world):
    now = _now()
    world.route_row(world.a, now)
    world.route_row(world.a, now)
    cid, ids = world.turn(world.a)
    world.answer(world.a, cid, ids)
    before = _week0(world.a)
    assert (before.online_questions, before.other_online, len(before.chats)) == (2, 1, 1)
    # The chat is gone (its messages cascade with it); the route rows stay.
    world.drop_chat(cid)
    after = _week0(world.a)
    assert (after.online_questions, after.other_online, after.chats) == (2, 2, [])


def test_other_apps_and_temporary_chats_count_without_chats(world):
    now = _now()
    world.route_row(world.a, now, surface="openai_compat")
    w = _week0(world.a)
    assert (w.online_questions, w.other_online, w.chats) == (1, 1, [])


def test_two_answers_by_one_model_in_one_chat_each_count(world):
    now = _now()
    world.route_row(world.a, now)
    world.route_row(world.a, now)
    cid, first = world.turn(world.a)
    world.answer(world.a, cid, first)
    _, second = world.turn(world.a, cid, after=first.assistant_message_id)
    world.answer(world.a, cid, second)
    w = _week0(world.a)
    assert [(c.conversation_id, c.answers) for c in w.chats] == [(cid, 2)]
    assert w.other_online == 0


def test_household_counts_without_titles(world, monkeypatch):
    now = _now()
    world.route_row(world.a, now)
    world.route_row(world.a, now)
    world.route_row(world.b, now, model="chatgpt")
    cid, ids = world.turn(world.a)
    world.answer(world.a, cid, ids)
    world.ms.execute(
        "UPDATE web_conversations SET title = 'Secret lease plan' WHERE conversation_id = %s::uuid",
        (cid,),
    )

    class _U:
        def __init__(self, uid):
            self.id = uid

    monkeypatch.setattr("services.users.list_users", lambda: [_U(world.a), _U(world.b)])
    monkeypatch.setattr("services.users.display_labels_for", lambda ids: {i: None for i in ids})
    h = oa.household_week(world.a, 0, browser_tz="UTC")
    assert {m.user_id: m.online_questions for m in h.members} == {world.a: 2, world.b: 1}
    assert sorted((m.model, m.questions) for m in h.by_model) == [("chatgpt", 1), ("claude", 2)]
    blob = json.dumps([vars(m) for m in h.members] + [vars(m) for m in h.by_model], default=str)
    assert "Secret lease plan" not in blob and cid not in blob


def test_admin_audit_list_hides_other_members_chat_route(world, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("AUTH_ENABLED", "false")  # the dev admin is "default"
    now = _now()
    world.route_row(world.b, now)
    world.route_row("default", now)
    import main

    with TestClient(main.app) as client:
        other = client.get("/api/v1/audit", params={"as_user": world.b, "limit": 200}).json()
        own = client.get("/api/v1/audit", params={"limit": 200}).json()
    # The app's shutdown closed the store this test used: reconnect for the clean-up.
    world.ms = _connect()
    monkeypatch.setitem(config._instances, "metadata_store", world.ms)
    assert other["total"] == 0 and other["audit"] == []
    assert any(r["action_name"] == "chat_route" for r in own["audit"])


def test_fork_does_not_double_count(world):
    now = _now()
    for _ in range(2):
        world.route_row(world.a, now)
    cid, first = world.turn(world.a)
    world.answer(world.a, cid, first)
    _, second = world.turn(world.a, cid, after=first.assistant_message_id)
    world.answer(world.a, cid, second)

    before = _week0(world.a)
    assert [(c.conversation_id, c.answers) for c in before.chats] == [(cid, 2)]

    fork = conv.fork_conversation(
        UserContext(user_id=world.a, role="user", is_authenticated=True),
        cid,
        second.assistant_message_id,
    )
    world.chats.append(str(fork.conversation_id))
    after = _week0(world.a)
    assert [(c.conversation_id, c.answers) for c in after.chats] == [(cid, 2)]
    assert after.other_online == before.other_online == 0

    # Delete the original: the fork now holds the two answers.
    world.drop_chat(cid)
    left = _week0(world.a)
    assert [(c.conversation_id, c.answers) for c in left.chats] == [(str(fork.conversation_id), 2)]


def test_failed_attempt_counts_as_went_online(world):
    now = _now()
    world.route_row(world.a, now)
    cid, ids = world.turn(world.a)
    world.answer(world.a, cid, ids, content="", status="error")
    w = _week0(world.a)
    assert w.online_questions == 1
    assert [(c.conversation_id, c.answers) for c in w.chats] == [(cid, 1)]
    assert w.other_online == 0


def test_retry_after_failed_answer_moves_to_other_online(world):
    now = _now()
    world.route_row(world.a, now)
    world.route_row(world.a, now)
    cid, ids = world.turn(world.a)
    world.answer(world.a, cid, ids, content="", status="error")
    # The real replace path: the blank failed answer's question is deleted (FK cascade).
    _, retry = world.turn(
        world.a,
        cid,
        after=ids.assistant_message_id,
        replaces=ids.user_message_id,
    )
    world.answer(world.a, cid, retry)
    gone = world.ms.fetch_one(
        "SELECT COUNT(*) AS n FROM web_messages WHERE message_id = ANY(%s::uuid[])",
        ([ids.user_message_id, ids.assistant_message_id],),
    )
    assert gone["n"] == 0
    w = _week0(world.a)
    assert w.online_questions == 2
    assert [(c.conversation_id, c.answers) for c in w.chats] == [(cid, 1)]
    assert w.other_online == 1


def test_a_fresh_install_has_the_route_migration_row(world):
    """D13: ``recorded_since`` reads the 099 row the migration loop leaves."""
    assert oa.recorded_since() is not None
