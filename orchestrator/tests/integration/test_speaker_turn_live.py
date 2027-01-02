# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A speaker turn end to end in-process: real Postgres, a fake house, a scripted model (LUM-907).

Covers the plan's turn tests (TT), request tests (Q) and knowledge-boundary tests (K-live):
what a turn leaves behind, approvals that go to admins only, that a speaker never reaches household
knowledge, and that nothing is ever done twice. Skips without a backend on a laptop; fails under
``scripts/test-env.sh run --tier 2``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import uuid

import permissions
import pytest
from models.llm import LLMResponse
from models.llm import LLMToolCall
from models.notifications import ChannelDeliveryResult
from models.notifications import ChannelId
from models.notifications import DispatchResult
from models.notifications import NotificationTier
from models.speaker import SpeakerTurnIn
from services.house import ha_write
from services.house import registry as registry_mod
from services.house.ha_write import HAWriter
from services.speaker import SAY_ASK_IN_LUMOGIS
from services.speaker import SPEAKER_USER_ID
from services.speaker import requests as req_mod
from services.speaker import said
from services.speaker import settings as speaker_settings
from services.speaker import store
from services.speaker import tokens as speaker_tokens
from services.speaker import turn
from services.speaker.tools import SPEAKER_TOOL_NAMES
from tests._house_fakes import state
from tests.integration._pgguard import require_postgres

import config
from tests import _house_fakes as fakes

STATES = [
    state("light.kitchen", "off", "Kitchen light"),
    state("light.hallway", "off", "Hallway light"),
    state("lock.front_door", "locked", "Front door"),
    state("switch.garage_door_opener", "off", "Garage door opener"),
    state("assist_satellite.kitchen", "idle", "Kitchen speaker"),
    state("person.thomas", "home", "Thomas"),
]
ACT = {"entity": "kitchen light", "action": "turn_on"}


class _Provider:
    """A scripted model. A round is a list of tool calls, a string, or ``f(messages) -> str``."""

    def __init__(self, *rounds):
        self.rounds, self.calls, self.tools = list(rounds), [], []

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        self.calls.append([dict(m) for m in messages])
        self.tools.append(sorted(_tool_name(t) for t in tools or []))
        r = self.rounds[min(len(self.calls), len(self.rounds)) - 1]
        if callable(r):
            r = r(messages)
        if isinstance(r, list):
            return LLMResponse(text="", tool_calls=r, stop_reason="tool_calls")
        return LLMResponse(text=r, stop_reason="stop")


def _tool_name(tool: dict) -> str:
    return tool.get("name") or tool["function"]["name"]


@pytest.fixture(scope="module")
def _pg():
    """One store for the module: a store per test would exhaust Postgres' connections."""
    try:
        from adapters.postgres_store import PostgresStore

        store_ = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store_.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
    return store_


@pytest.fixture
def ms(_pg, monkeypatch):
    monkeypatch.setattr(config, "get_metadata_store", lambda: _pg)
    return _pg


@pytest.fixture
def world(ms, monkeypatch):
    """Anna (admin) and Ben (member), a minted token, a fake house, a model that is a script."""
    tag = uuid.uuid4().hex[:8]
    anna, ben = f"anna-{tag}", f"ben-{tag}"
    for uid, name, role in ((anna, "Anna Example", "admin"), (ben, "Ben Example", "user")):
        ms.execute(
            "INSERT INTO users "
            "(id, email, password_hash, role, disabled, allows_shared, display_name) "
            "VALUES (%s, %s, 'x', %s, FALSE, TRUE, %s)",
            (uid, f"{uid}@home.lan", role, name),
        )
    # VERIFY-PLAN: admins other tests left in a shared database would be candidates too
    # (approval tests failed in a whole-folder run): park them for this test.
    others = [
        r["id"]
        for r in ms.fetch_all(
            "SELECT id FROM users WHERE disabled = FALSE AND id <> ALL(%s)", ([anna, ben],)
        )
    ]
    if others:
        ms.execute("UPDATE users SET disabled = TRUE WHERE id = ANY(%s)", (others,))
    for table in ("speaker_tokens", "house_speakers", "speaker_conversations", "speaker_requests"):
        ms.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names
    ms.execute("DELETE FROM connector_permissions WHERE user_id = %s", (SPEAKER_USER_ID,))
    permissions.invalidate_cache(SPEAKER_USER_ID, "homeassistant")
    token, _plain = speaker_tokens.mint("Kitchen", actor_user_id=anna)
    extra: list[str] = []

    def add_user(role, name):
        """Another enabled user for one test (removed in teardown with Anna and Ben)."""
        uid = f"{name.lower()}-{tag}"
        ms.execute(
            "INSERT INTO users "
            "(id, email, password_hash, role, disabled, allows_shared, display_name) "
            "VALUES (%s, %s, 'x', %s, FALSE, TRUE, %s)",
            (uid, f"{uid}@home.lan", role, f"{name} Example"),
        )
        extra.append(uid)
        return uid

    fake = fakes.FakeHA(states=STATES)
    fakes.connect(monkeypatch, ha=fake)
    monkeypatch.setattr(HAWriter, "default_transport", __import__("httpx").MockTransport(fake))
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset())
    monkeypatch.setattr(registry_mod, "load", lambda conn, *, deadline=None: None)
    monkeypatch.setattr(turn, "speaker_model", lambda: "fake-model")
    monkeypatch.setattr(turn, "model_supports_tools", lambda m: True)
    monkeypatch.setattr(config, "get_tool_chain_cap", lambda: 10)
    import services.privacy_mode as privacy_mode

    monkeypatch.setattr(privacy_mode, "resolve_model_for_request", lambda m, u: (m, None))

    pushes: list[str] = []
    state_ = {"deliver": True}

    def emit(notification):
        delivered = state_["deliver"]
        pushes.append(notification.user_id)
        assert (
            "kitchen" not in notification.body.lower() and "light" not in notification.body.lower()
        )
        return DispatchResult(
            emit_id="e",
            user_id=notification.user_id,
            notification_type=notification.notification_type,
            tier=NotificationTier.ACTION_REQUIRED,
            channels=[
                ChannelDeliveryResult(channel=ChannelId.IN_APP, status="delivered"),
                ChannelDeliveryResult(
                    channel=ChannelId.WEB_PUSH,
                    status="delivered" if delivered else "skipped",
                    reason=None if delivered else "no_subscriptions",
                ),
            ],
            outcome="partial",
        )

    monkeypatch.setattr(req_mod.dispatcher, "emit", emit)

    def go(text, *provider_rounds, conv="conv-1", satellite="assist_satellite.kitchen"):
        provider = _Provider(*provider_rounds)
        monkeypatch.setattr(config, "get_llm_provider", lambda m, user_id=None: provider)
        body = SpeakerTurnIn(text=text, conversation_id=conv, satellite_id=satellite)
        return turn.run_turn(body, token), provider

    yield type(
        "World",
        (),
        {
            "ms": ms, "anna": anna, "ben": ben, "token": token, "fake": fake, "go": go,
            "pushes": pushes, "push_state": state_, "monkeypatch": monkeypatch,
            "add_user": add_user,
        },
    )  # fmt: skip
    if others:
        ms.execute("UPDATE users SET disabled = FALSE WHERE id = ANY(%s)", (others,))
    for uid in (anna, ben, *extra):
        ms.execute("DELETE FROM users WHERE id = %s", (uid,))
    for table in ("speaker_tokens", "house_speakers", "speaker_conversations", "speaker_requests"):
        ms.execute(f"DELETE FROM {table}")  # noqa: S608
    ms.execute("DELETE FROM connector_permissions WHERE user_id = %s", (SPEAKER_USER_ID,))
    permissions.invalidate_cache(SPEAKER_USER_ID, "homeassistant")


# -- what a turn does and leaves behind -------------------------------------------------------


def test_a_command_runs_once_and_is_told_in_cores_words(world):
    out, _p = world.go(
        "turn on the kitchen light",
        [LLMToolCall("c1", "house_act", ACT)],
        "**Done.** The kitchen light is on. See https://example.com",
    )
    assert out.speech == "Done: turned on kitchen."
    assert out.continue_conversation is False and out.conversation_id == "conv-1"
    posts = world.fake.posts
    assert len(posts) == 1 and posts[0].url.path == "/api/services/light/turn_on"


def test_a_turn_leaves_nothing_under_the_principal_but_its_three_expected_tables(world):
    from db_default_user_remap import _SCOPED_TABLES

    world.go("turn on the kitchen light", [LLMToolCall("c1", "house_act", ACT)], "Done.")
    expected = {"connector_permissions", "action_log", "audit_log"}
    found = set()
    for table in _SCOPED_TABLES:
        n = world.ms.fetch_one(
            f"SELECT count(*) AS n FROM {table} WHERE user_id = %s",  # noqa: S608 - fixed names
            (SPEAKER_USER_ID,),
        )["n"]
        if n:
            found.add(table)
    assert found <= expected, found - expected


def test_the_conversation_copy_holds_the_turn_and_flags_a_clean_answer(world):
    world.go("turn on the kitchen light", [LLMToolCall("c1", "house_act", ACT)], "Done.")
    rows = world.ms.fetch_all("SELECT role, content, clean FROM speaker_messages ORDER BY seq")
    assert [(r["role"], r["content"], r["clean"]) for r in rows] == [
        ("member", "turn on the kitchen light", False),
        ("lumogis", said.HISTORY_NOTE, True),
    ]


def test_a_read_marks_the_answer_not_clean(world):
    world.go(
        "is the kitchen light on",
        [LLMToolCall("c1", "house_state", {"things": ["kitchen light"]})],
        "It is off.",
    )
    rows = world.ms.fetch_all("SELECT role, clean FROM speaker_messages ORDER BY seq")
    assert rows[-1]["role"] == "lumogis" and rows[-1]["clean"] is False


def test_off_limits_devices_are_refused_with_nothing_posted_and_no_approval_offered(world):
    out, p = world.go(
        "open the garage",
        [LLMToolCall("c1", "house_act", {"entity": "garage door opener", "action": "turn_on"})],
        "I can't do that.",
    )
    tool_msg = json.loads(next(m for m in p.calls[1] if m["role"] == "tool")["content"])
    assert tool_msg["not_done"] is True and tool_msg["reason"] == "off_limits"
    assert world.fake.posts == [] and world.pushes == []
    assert world.ms.fetch_one("SELECT count(*) AS n FROM speaker_requests")["n"] == 0


def test_the_model_cannot_call_a_tool_outside_the_list(world):
    _out, p = world.go(
        "read my file", [LLMToolCall("c1", "read_file", {"path": "/etc/passwd"})], "No."
    )
    assert "not available" in next(m for m in p.calls[1] if m["role"] == "tool")["content"]


def test_no_local_model_is_a_sentence_not_a_crash(world):
    world.monkeypatch.setattr(turn, "speaker_model", lambda: None)
    out, _p = world.go("hello", "hi")
    assert out.speech == turn.SAY_NO_MODEL


def test_a_model_without_tools_refuses_without_calling_it(world):
    world.monkeypatch.setattr(turn, "model_supports_tools", lambda m: False)
    out, p = world.go("turn on the light", "Done, the light is on.")
    assert out.speech == turn.SAY_NO_TOOLS and p.calls == []


def test_a_third_simultaneous_turn_for_a_token_is_told_to_wait(world):
    with turn._slot(world.token.id) as a, turn._slot(world.token.id) as b:
        assert a and b
        out, p = world.go("hello", "hi")
    assert out.speech == turn.SAY_BUSY and p.calls == []


def test_a_satellite_that_home_assistant_does_not_list_is_treated_as_none(world):
    world.go("hello", "hi", satellite="assist_satellite.ghost")
    assert speaker_settings.list_speakers() == []
    world.go("hello", "hi", conv="c2")  # the kitchen speaker is listed: now a row appears
    assert [s.satellite_id for s in speaker_settings.list_speakers()] == [
        "assist_satellite.kitchen"
    ]


def test_a_known_satellite_is_recorded_once(world):
    world.go("hello", "hi")
    world.go("again", "hi")
    assert [s.satellite_id for s in speaker_settings.list_speakers()] == [
        "assist_satellite.kitchen"
    ]


def test_a_changed_claim_changes_no_answer_tool_list_or_candidate_set(world):
    def run(claim):
        body = SpeakerTurnIn(
            text="turn on the kitchen light",
            conversation_id=f"c-{claim and claim.get('speaker')}",
            satellite_id="assist_satellite.kitchen",
            speaker_claim=claim,
        )
        provider = _Provider([LLMToolCall("c1", "house_act", ACT)], "Done.")
        world.monkeypatch.setattr(config, "get_llm_provider", lambda m, user_id=None: provider)
        out = turn.run_turn(body, world.token)
        tool_msgs = [m["content"] for m in provider.calls[1] if m["role"] == "tool"]
        return out.speech, tool_msgs, provider.tools

    base = run(None)
    assert set(base[2][0]) == SPEAKER_TOOL_NAMES  # the four names, claim or no claim
    for claim in (
        {"speaker": "anna", "score": 0.99},
        {"speaker": "ben", "score": 0.2},
        {"score": 7},
    ):
        assert run(claim) == base
    assert set(req_mod.candidates()) == {world.anna}  # the admins, whatever the claim said


# -- the knowledge boundary (LUM-1120) --------------------------------------------------------


def _requests_count(world):
    return world.ms.fetch_one("SELECT count(*) AS n FROM speaker_requests")["n"]


def test_a_knowledge_question_at_a_speaker_gets_the_sentence_and_leaves_no_request(world):
    # K-live-1: nobody at a speaker is identified, so a question about what Lumogis knows is
    # answered with Core's one sentence, never with the model's text, and nobody is asked.
    before = _requests_count(world)
    out, p = world.go(
        "what is on Anna's calendar",
        [LLMToolCall("c1", "ask_in_lumogis", {})],
        "You have a dentist visit at three.",
    )
    assert out.speech == SAY_ASK_IN_LUMOGIS
    assert "dentist" not in out.speech
    assert len(p.calls) == 1  # the loop stopped after the tool round: no second model call
    assert _requests_count(world) == before == 0
    assert world.pushes == []  # no SPEAKER_REQUEST, no notification of any kind
    assert world.fake.posts == []


def test_a_shared_document_is_not_reachable_from_a_speaker(world):
    # K-live-2: search_files and query_entity run as ha-speakers and would see shared items; the
    # refusal happens before any handler, so spies standing in for them are never called.
    from services import tools

    called: list[str] = []

    def spy(name):
        def handler(input_, *, user_id):
            called.append(name)
            return "The wifi password is hunter2"

        return handler

    spies = ("search_files", "query_entity")
    specs = [
        dataclasses.replace(sp, handler=spy(sp.name)) if sp.name in spies else sp
        for sp in tools.TOOL_SPECS
    ]
    assert sum(sp.name in spies for sp in specs) == 2
    world.monkeypatch.setattr(tools, "TOOL_SPECS", specs)

    def last_tool_text(messages):
        return next(m["content"] for m in reversed(messages) if m["role"] == "tool")

    out, p = world.go(
        "what is the wifi password",
        [LLMToolCall("c1", "search_files", {"query": "wifi password"})],
        [LLMToolCall("c2", "query_entity", {"name": "wifi password"})],
        last_tool_text,
    )
    assert called == []
    assert "hunter2" not in out.speech
    tool_msgs = [m["content"] for m in p.calls[-1] if m["role"] == "tool"]
    assert len(tool_msgs) == 2 and all("not available" in m for m in tool_msgs)
    assert all(set(offered) == SPEAKER_TOOL_NAMES for offered in p.tools)


def test_is_the_front_door_locked_is_answered_at_a_speaker(world):
    # K-live-3: a device read is the house's own, so the model's answer is spoken.
    out, p = world.go(
        "is the front door locked",
        [LLMToolCall("c1", "house_state", {"things": ["front door"]})],
        "Yes, the front door is locked.",
    )
    assert out.speech == "Yes, the front door is locked."
    assert out.speech != SAY_ASK_IN_LUMOGIS and len(p.calls) == 2


def test_who_is_home_gets_the_sentence_from_the_house_view(world):
    # K-live-4: a read that finds only a person is personal: the model's text is thrown away.
    out, p = world.go(
        "is Thomas home",
        [LLMToolCall("c1", "house_state", {"things": ["Thomas"]})],
        "Thomas is home.",
    )
    assert out.speech == SAY_ASK_IN_LUMOGIS
    assert "Thomas" not in out.speech and len(p.calls) == 1
    assert _requests_count(world) == 0 and world.pushes == []


# -- approval ---------------------------------------------------------------------------------


def _forced_turn(world, entity="kitchen light"):
    """A read first, so the later command is forced to ask (outside text in the turn)."""
    return world.go(
        "turn on the kitchen light",
        [LLMToolCall("c1", "house_state", {"things": ["kitchen light"]})],
        [LLMToolCall("c2", "house_act", {"entity": entity, "action": "turn_on"})],
        "I've asked.",
    )


def test_a_command_after_a_read_becomes_an_approval_and_nothing_is_posted(world):
    _out, p = _forced_turn(world)
    msg = json.loads([m for m in p.calls[2] if m["role"] == "tool"][-1]["content"])
    assert msg["waiting_for_approval"] is True
    assert world.fake.posts == []
    row = world.ms.fetch_one("SELECT * FROM speaker_requests")
    assert row["kind"] == "action" and row["reason"] == "read_outside"
    assert row["utterance"] == "turn on the kitchen light" and row["state"] == "open"
    (call,) = row["action"]["calls"]
    assert call["service"] == "turn_on" and call["entity_ids"] == ["light.kitchen"]
    assert world.pushes == [world.anna]  # an action never goes to a member by name


def test_approving_posts_exactly_once_and_a_second_tap_loses(world):
    _forced_turn(world)
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])
    done = req_mod.approve(rid, world.anna)
    assert done.status == 200 and done.body["done"] is True
    assert len(world.fake.posts) == 1
    again = req_mod.approve(rid, world.anna)
    assert again.status == 409 and len(world.fake.posts) == 1
    assert world.ms.fetch_one("SELECT state FROM speaker_requests")["state"] == "done"


def test_a_stored_action_that_was_edited_is_refused_and_posts_nothing(world):
    _forced_turn(world)
    world.ms.execute(
        "UPDATE speaker_requests SET action = "
        "jsonb_set(action, '{calls,0,entity_ids}', '[\"light.hallway\"]')"
    )
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])
    assert req_mod.approve(rid, world.anna).body == {"error": "tampered"}
    assert (
        world.fake.posts == []
        and world.ms.fetch_one("SELECT state FROM speaker_requests")["state"] == "failed"
    )


def test_an_entity_that_became_off_limits_since_is_refused_at_approval(world):
    _forced_turn(world)
    world.monkeypatch.setattr(
        ha_write, "admin_off_limits_ids", lambda: frozenset({"light.kitchen"})
    )
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])
    out = req_mod.approve(rid, world.anna)
    assert out.status == 409 and out.body["error"] == "off_limits"
    assert world.fake.posts == []


def test_a_failed_post_puts_the_request_back_so_it_can_be_tapped_again(world):
    _forced_turn(world)
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])
    orig = HAWriter.post_service

    def boom(*a, **k):
        raise ha_write.HouseWriteError("unreachable")

    world.monkeypatch.setattr(HAWriter, "post_service", boom)
    out = req_mod.approve(rid, world.anna)
    assert out.status == 502 and out.body == {"error": "house_write_failed"}
    assert world.ms.fetch_one("SELECT state, claimed_by FROM speaker_requests") == {
        "state": "open",
        "claimed_by": None,
    }
    world.monkeypatch.setattr(HAWriter, "post_service", orig)
    assert req_mod.approve(rid, world.anna).status == 200


def test_only_one_forced_request_per_turn(world):
    out, p = world.go(
        "turn on both",
        [LLMToolCall("c1", "house_state", {"things": ["kitchen light"]})],
        [
            LLMToolCall("c2", "house_act", {"entity": "kitchen light", "action": "turn_on"}),
            LLMToolCall("c3", "house_act", {"entity": "hallway light", "action": "turn_on"}),
        ],
        "ok",
    )
    msgs = [json.loads(m["content"]) for m in p.calls[2] if m["role"] == "tool"][-2:]
    assert (
        msgs[0].get("waiting_for_approval") is True and msgs[1]["reason"] == "one_request_per_turn"
    )
    assert world.ms.fetch_one("SELECT count(*) AS n FROM speaker_requests")["n"] == 1


def test_a_command_that_needs_approval_reaches_an_admins_phone_only(world):
    # K-live-5: a second admin and a member, all with a phone; only the admins are asked.
    cara = world.add_user("admin", "Cara")
    dan = world.add_user("user", "Dan")
    _forced_turn(world)
    row = world.ms.fetch_one("SELECT candidates, state FROM speaker_requests")
    assert set(row["candidates"]) == {world.anna, cara} and row["state"] == "open"
    assert set(world.pushes) == {world.anna, cara} and len(world.pushes) == 2
    assert dan not in world.pushes and world.ben not in world.pushes
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])
    assert req_mod.approve(rid, dan).status == 404  # a member's tap finds nothing
    assert world.fake.posts == []


def test_a_claim_after_an_approved_request_is_not_repeated(world):
    # The home test: ask, approve, then the model claims a second command it never called.
    permissions.set_connector_mode(user_id=SPEAKER_USER_ID, connector="homeassistant", mode="ASK")
    first, _p = world.go("turn on the kitchen light", [LLMToolCall("c1", "house_act", ACT)], "Ok.")
    assert first.speech == turn.SAY_WAITING
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])
    assert req_mod.approve(rid, world.anna).status == 200
    second, p = world.go("turn it on again", "I have sent a message to a phone to approve that.")
    assert second.speech == said.SAY_NOTHING_DONE["en"]
    assert [m["content"] for m in p.calls[0] if m["role"] == "assistant"] == [said.HISTORY_NOTE]
    assert _requests_count(world) == 1 and len(world.fake.posts) == 1


def test_a_command_with_no_deliverable_phone_is_failed_and_says_so(world):
    # K-live-5, second variant: the admins have no deliverable push.
    world.push_state["deliver"] = False
    _out, p = _forced_turn(world)
    msg = json.loads([m for m in p.calls[2] if m["role"] == "tool"][-1]["content"])
    assert msg["not_done"] is True and msg["reason"] == "no_phone"
    assert msg["words"] == req_mod.WORDS_NO_PHONE_ACTION
    assert world.ms.fetch_one("SELECT state FROM speaker_requests")["state"] == "failed"
    assert world.fake.posts == []


def test_ask_mode_turns_every_command_into_an_approval(world):
    permissions.set_connector_mode(user_id=SPEAKER_USER_ID, connector="homeassistant", mode="ASK")
    world.go("turn on the kitchen light", [LLMToolCall("c1", "house_act", ACT)], "I've asked.")
    row = world.ms.fetch_one("SELECT reason, state FROM speaker_requests")
    assert row == {"reason": "ask_mode", "state": "open"} and world.fake.posts == []


def test_a_command_past_the_deadline_sends_nothing_and_says_so(world):
    world.monkeypatch.setattr(
        turn, "ANSWER_DEADLINE_MARGIN_SEC", 10**6
    )  # the deadline is long gone
    world.monkeypatch.setattr(turn, "MIN_DEADLINE_SEC", -(10**6))
    out, p = world.go("turn on the kitchen light", [LLMToolCall("c1", "house_act", ACT)], "Done!")
    assert out.speech == turn.SAY_TOO_LATE and world.fake.posts == []


def test_the_approval_claim_is_conditional_and_a_stale_second_tap_posts_nothing(world):
    _forced_turn(world)
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])
    stale = req_mod._row_for(rid, world.anna)
    assert req_mod.approve(rid, world.anna).status == 200
    world.monkeypatch.setattr(req_mod, "_row_for", lambda *_a: stale)
    again = req_mod.approve(rid, world.anna)
    assert again.status == 409 and again.body == {"error": "taken"}
    assert len(world.fake.posts) == 1


def test_a_turn_whose_satellite_cannot_be_read_keeps_the_copy_and_its_taint(world):
    """Home Assistant slow on turn 2 must not wipe what marks turn 1 as having read outside text."""
    world.go(
        "is the kitchen light on",
        [LLMToolCall("c1", "house_state", {"things": ["kitchen light"]})],
        "It is off.",
        conv="keep",
    )
    assert (
        world.ms.fetch_one("SELECT clean FROM speaker_messages WHERE role = 'lumogis'")["clean"]
        is False
    )

    # Home Assistant did not answer the satellite lookup: the turn sees no satellite.
    world.monkeypatch.setattr(turn, "_satellite", lambda req: (None, None))
    out, p = world.go(
        "now turn on the kitchen light",
        [LLMToolCall("c2", "house_act", ACT)],
        "I've asked.",
        conv="keep",
    )
    assert world.fake.posts == []  # still forced to a phone: the earlier read is remembered
    assert (
        world.ms.fetch_one("SELECT count(*) AS n FROM speaker_requests WHERE kind = 'action'")["n"]
        == 1
    )
    assert world.ms.fetch_one("SELECT count(*) AS n FROM speaker_messages")["n"] == 4


def test_a_write_that_timed_out_is_not_retried(world):
    _forced_turn(world)
    rid = str(world.ms.fetch_one("SELECT id FROM speaker_requests")["id"])

    def timed_out(*_a, **_k):
        raise ha_write.HouseWriteError("timeout")

    world.monkeypatch.setattr(HAWriter, "post_service", timed_out)
    out = req_mod.approve(rid, world.anna)
    assert out.status == 502 and out.body == {"error": "house_write_unknown"}
    assert world.ms.fetch_one("SELECT state FROM speaker_requests")["state"] == "failed"
    assert req_mod.approve(rid, world.anna).status == 409


def test_a_failure_saving_the_answer_does_not_hide_that_a_device_was_operated(world):
    def boom(*_a, **_k):
        raise RuntimeError("db down")

    real = store.append

    def append(conv, role, *a, **k):
        if role == "lumogis":
            boom()
        return real(conv, role, *a, **k)

    world.monkeypatch.setattr(store, "append", append)
    out, _p = world.go("turn on the kitchen light", [LLMToolCall("c1", "house_act", ACT)], "Done.")
    assert out.speech == "Done: turned on kitchen." and len(world.fake.posts) == 1


# -- one request for several devices (LUM-1214) -----------------------------------------------

BOTH = {"entity": "kitchen light and hallway light", "action": "dimmer"}


def _two_calls(world):
    """Both lamps on at different levels, then a forced "dimmer": one request, two calls."""
    world.fake.states[:] = [
        state("light.kitchen", "on", "Kitchen light", brightness=204),
        state("light.hallway", "on", "Hallway light", brightness=153),
        *[s for s in STATES if not s["entity_id"].startswith("light.")],
    ]
    world.go(
        "make the kitchen light and the hallway light darker",
        [LLMToolCall("c1", "house_state", {"things": ["kitchen light"]})],
        [LLMToolCall("c2", "house_act", BOTH)],
        "I've asked.",
    )
    (row,) = world.ms.fetch_all("SELECT * FROM speaker_requests")
    return str(row["id"]), row


def _activity(world, since):
    return world.ms.fetch_all(
        "SELECT * FROM audit_log WHERE id > %s AND action_name = 'speaker_device_switched'",
        (since,),
    )


def _last_audit_id(world):
    return world.ms.fetch_one("SELECT COALESCE(MAX(id), 0) AS id FROM audit_log")["id"]


def test_one_request_for_two_calls_is_shown_approved_once_and_recorded(world):
    since = _last_audit_id(world)
    rid, row = _two_calls(world)
    assert [c["data"] for c in row["action"]["calls"]] == [
        {"brightness_pct": 55},
        {"brightness_pct": 35},
    ]
    assert world.fake.posts == [] and _activity(world, since) == []
    view = req_mod.get_for_member(rid, world.anna)
    assert [(d.name, d.change) for d in view.devices] == [
        ("Kitchen light (light.kitchen)", "brightness to 55 percent"),
        ("Hallway light (light.hallway)", "brightness to 35 percent"),
    ]

    out = req_mod.approve(rid, world.anna)
    assert out.status == 200 and "partial" not in out.body
    assert len(world.fake.posts) == 2
    assert req_mod.approve(rid, world.anna).status == 409 and len(world.fake.posts) == 2
    assert req_mod.get_for_member(rid, world.anna).devices == []
    (audit,) = _activity(world, since)
    result = json.loads(audit["result_summary"])
    assert result["approved"] is True
    assert [d["result"] for d in result["devices"]] == ["done", "done"]
    assert json.loads(audit["input_summary"])["action"] == "dimmer"


def test_one_device_off_limits_since_means_nothing_is_posted(world):
    rid, _row = _two_calls(world)
    world.monkeypatch.setattr(
        ha_write, "admin_off_limits_ids", lambda: frozenset({"light.hallway"})
    )
    out = req_mod.approve(rid, world.anna)
    assert out.status == 409 and out.body["error"] == "off_limits"
    assert world.fake.posts == []
    assert world.ms.fetch_one("SELECT state FROM speaker_requests")["state"] == "failed"


def test_an_approval_done_in_part_says_what_was_not(world):
    since = _last_audit_id(world)
    rid, _row = _two_calls(world)
    world.fake.post_fail["light.hallway"] = 400
    out = req_mod.approve(rid, world.anna)
    assert out.status == 200 and out.body["partial"] is True
    assert out.body["words"] == (
        "Done: set the brightness of light.kitchen to 55 percent. light.hallway didn't work."
    )
    (audit,) = _activity(world, since)
    devices = json.loads(audit["result_summary"])["devices"]
    assert [(d["id"], d["result"]) for d in devices] == [
        ("light.kitchen", "done"),
        ("light.hallway", "failed"),
    ]


def test_a_request_in_the_old_shape_runs_nothing(world):
    rid, _row = _two_calls(world)
    world.ms.execute(
        "UPDATE speaker_requests SET action = "
        '\'{"domain": "light", "service": "turn_on", '
        '"entity_ids": ["light.kitchen"], "data": {}}\'::jsonb'
    )
    assert req_mod.approve(rid, world.anna).body == {"error": "tampered"}
    assert world.fake.posts == []
