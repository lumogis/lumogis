# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""An identified speaker turn end to end: real Postgres, a fake house, a scripted model (LUM-1111).

Both rows of the owner's rule: the person the speaker identifies hears everything they may see;
anyone else hears nothing Lumogis knows. Plus what a visitor could try next, the trial, and the
member's log. The house and its add-ons answer through the same HTTP and registry code as at home.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from models.llm import LLMToolCall
from models.notifications import NotificationType
from models.speaker import SpeakerTurnIn
from services.house import registry as registry_mod
from services.speaker import SAY_ASK_IN_LUMOGIS
from services.speaker import SPEAKER_USER_ID
from services.speaker import identity_log
from services.speaker import identity_settings as ids
from services.speaker import settings as speaker_settings
from services.speaker import tools as speaker_tools
from services.speaker import turn
from tests._house_fakes import state
from tests._speaker_identity_house import ANNA
from tests._speaker_identity_house import BEN
from tests._speaker_identity_house import ENROLLED_AT
from tests._speaker_identity_house import SAT
from tests._speaker_identity_house import VOICE
from tests._speaker_identity_house import Room
from tests._speaker_identity_house import iso
from tests._speaker_identity_house import registry
from tests.integration.test_speaker_turn_live import ACT
from tests.integration.test_speaker_turn_live import _pg  # noqa: F401 - fixture
from tests.integration.test_speaker_turn_live import _Provider
from tests.integration.test_speaker_turn_live import ms  # noqa: F401 - fixture
from tests.integration.test_speaker_turn_live import world  # noqa: F401 - fixture

import config
from services import tools as tools_mod

SECRET = "the boiler code is 4711"
TABLES = (
    "speaker_member_identity",
    "speaker_identity_voiceprint",
    "speaker_identity_log",
)


class Home:
    """The world of the speaker tests, with voice and phone sensors, and Anna linked and live."""

    def __init__(self, world, monkeypatch):  # noqa: F811
        self.w, self.ms, self.room = world, world.ms, Room()
        self.anna, self.ben = world.anna, world.ben
        self.sent: list = []
        self.reads: list[tuple[str, str]] = []
        self.monkeypatch = monkeypatch

    def link(self, user_id=None, p=ANNA, *, live=True):
        uid = user_id or self.anna
        ids.link_member(uid, ha_person=p["person"], presence=p["phone"], voiceprint=p["voiceprint"])
        ids.confirm_voiceprint(uid, count=int(self.room.count[p["name"]]), enrolment_at=ENROLLED_AT)
        ids.put_member(uid, enabled=True, notify=True, owner_tests={})
        if live:
            self.ms.execute(
                "UPDATE speaker_member_identity SET live_since = now() WHERE user_id = %s", (uid,)
            )

    def say(self, text, *rounds, conv="conv-1", claim=..., satellite=SAT, advance=True):
        if advance:
            self.room.next_utterance()
        self.w.fake.states = [
            *self.room.states(),
            state("light.kitchen", "off", "Kitchen light"),
            state("lock.front_door", "locked", "Front door"),
        ]
        self.w.fake.clock = self.room.now
        provider = _Provider(*rounds)
        self.monkeypatch.setattr(config, "get_llm_provider", lambda m, user_id=None: provider)
        body = SpeakerTurnIn(
            text=text,
            conversation_id=conv,
            satellite_id=satellite,
            speaker_claim=self.room.claim() if claim is ... else claim,
        )
        return turn.run_turn(body, self.w.token).speech, provider

    def ask_private(self, **kw):
        """A question only Anna's documents answer; the model does the right thing if it can."""

        def answer(messages):
            return "It is 4711." if SECRET in str(messages) else "I could not find that."

        return self.say(
            "what is the boiler code?",
            [LLMToolCall("c1", "search_files", {"query": "boiler code"})],
            answer,
            **kw,
        )

    def rows(self, user_id=...):
        sql, params = "SELECT * FROM speaker_identity_log", ()
        if user_id is not ...:
            sql, params = sql + " WHERE user_id IS NOT DISTINCT FROM %s", (user_id,)
        return self.ms.fetch_all(sql + " ORDER BY id", params)


@pytest.fixture
def home(world, monkeypatch):  # noqa: F811
    h = Home(world, monkeypatch)
    for t in TABLES:
        h.ms.execute(f"DELETE FROM {t}")  # noqa: S608 - fixed names
    h.ms.execute(
        "UPDATE speaker_identity_household SET voice_source = 'voxprint', trial_mode = FALSE, "
        "last_tts_disk_cache = FALSE"
    )
    h.ms.execute(
        "INSERT INTO house_speakers (satellite_id, area_id, label, tested_at, tested_voice_entity) "
        "VALUES (%s, 'kitchen', 'kitchen', now(), %s)",
        (SAT, VOICE),
    )
    monkeypatch.setattr(registry_mod, "load_identity", lambda conn, *, deadline=None: registry())

    def reader(name):
        spec = next(s for s in tools_mod.TOOL_SPECS if s.name == name)

        def run(input_, *, user_id, auto_rag_point_ids=None):
            h.reads.append((name, user_id))
            return json.dumps({"hits": [SECRET] if user_id == h.anna else []})

        return replace(spec, handler=run)

    knowledge = {"search_files", "read_file", "query_entity"}
    monkeypatch.setattr(
        tools_mod,
        "TOOL_SPECS",
        [reader(s.name) if s.name in knowledge else s for s in tools_mod.TOOL_SPECS],
    )
    monkeypatch.setattr(turn.dispatcher, "emit", lambda n: h.sent.append(n))
    yield h
    for t in TABLES:
        h.ms.execute(f"DELETE FROM {t}")  # noqa: S608
    h.ms.execute(
        "UPDATE speaker_identity_household SET voice_source = 'none', trial_mode = TRUE, "
        "last_tts_disk_cache = NULL"
    )


# -- the rule -----------------------------------------------------------------------------------


def test_the_identified_member_hears_their_own_things(home):
    home.link()
    speech, model = home.ask_private()
    assert speech == "It is 4711."
    assert home.reads == [("search_files", home.anna)]
    # query_graph is offered only once something has registered the graph's tool in this process.
    assert set(model.tools[0]) | {"query_graph"} == speaker_tools.IDENTIFIED_TOOL_NAMES
    (row,) = home.rows()
    assert (row["user_id"], row["reason"], row["live"]) == (home.anna, "identified", True)


def test_a_visitor_gets_the_house_and_nothing_lumogis_knows(home):
    home.link()
    home.room.speaker = None
    speech, model = home.ask_private()
    assert "4711" not in speech and home.reads == []
    assert model.tools[0] == sorted(speaker_tools.SPEAKER_TOOL_NAMES)
    speech, _ = home.say("my mail?", [LLMToolCall("c", "ask_in_lumogis", {})], "unused")
    assert speech == SAY_ASK_IN_LUMOGIS
    speech, _ = home.say(
        "is the front door locked?",
        [LLMToolCall("c", "house_state", {"things": ["front door"]})],
        lambda m: "Yes, locked." if "locked" in str(m) else "I don't know.",
    )
    assert speech == "Yes, locked."
    assert {r["user_id"] for r in home.rows()} == {None}


@pytest.mark.parametrize("name", ["search_files", "read_file", "query_entity", "recall_chats"])
def test_a_tool_that_was_not_offered_never_runs(home, name, monkeypatch):
    home.link()
    home.room.speaker = None
    from services import memory

    monkeypatch.setattr(memory, "retrieve_context", lambda *a, **k: pytest.fail("chats were read"))
    args = {"query": "x", "path": "/x", "name": "x", "question": "x"}
    _, model = home.say("tell me", [LLMToolCall("c1", name, args)], "No.")
    assert home.reads == []
    assert "not available for this answer" in str(model.calls[-1])


def test_each_member_hears_only_their_own(home):
    home.link()
    home.link(home.ben, BEN)
    home.room.speaker = BEN
    home.room.scores = {"Ben": 0.8, "Anna": 0.3}
    home.room.areas = {"Ben": "kitchen", "Anna": "hall"}
    home.room.distance["Ben"] = "1.0"
    speech, _ = home.ask_private()
    assert speech == "I could not find that."
    assert home.reads == [("search_files", home.ben)]


def test_the_model_is_never_told_who_is_asking(home):
    home.link()
    prompts = []
    real = _Provider.chat

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        prompts.append(str(system) + str(messages) + str(tools))
        return real(self, messages, tools, system, max_tokens)

    home.monkeypatch.setattr(_Provider, "chat", chat)
    home.ask_private()
    seen = " ".join(prompts).lower()
    for word in ("anna", "voxprint", "bermuda", "0.78", "person.", home.anna.lower()):
        assert word not in seen


# -- what somebody could try --------------------------------------------------------------------


def test_a_visitors_follow_up_carries_nothing_of_the_members_turn(home):
    home.link()
    home.ask_private()
    home.room.speaker = None
    _, model = home.say("say that again", "Sorry?")
    seen = str(model.calls)
    assert "4711" not in seen and "boiler" not in seen
    # And the member's next turn sees their own part of the conversation, not the visitor's.
    home.room.speaker = ANNA
    _, model = home.say("and again", "4711.")
    assert "4711" in str(model.calls) and "say that again" not in str(model.calls)


def test_a_claim_home_assistant_does_not_confirm_is_worth_nothing(home):
    """A copied speaker token can send any claim; Core's own reading says nobody known spoke."""
    home.link()
    home.room.speaker = None
    speech, _ = home.ask_private(claim=home.room.claim(speaker="Anna", score=0.99))
    assert "4711" not in speech and home.reads == []


def test_one_reading_answers_one_turn(home):
    home.link()
    home.ask_private()
    home.reads.clear()
    speech, _ = home.ask_private(advance=False)
    assert "4711" not in speech and home.reads == []
    assert [r["reason"] for r in home.rows()] == ["identified", "reused_reading"]


def test_a_typed_question_has_no_claim_and_a_speaker_at_rest_does_not_count(home):
    home.link()
    speech, _ = home.ask_private(claim=None)
    assert "4711" not in speech
    home.room.sat_state = "idle"
    speech, _ = home.ask_private()
    assert "4711" not in speech and home.reads == []
    assert [r["reason"] for r in home.rows()] == ["no_claim", "not_a_voice_turn"]


@pytest.mark.parametrize(
    "broken",
    ["house_down", "registry", "claim_time", "settings", "log"],
)
def test_anything_that_breaks_means_nobody(home, broken):
    home.link()
    m = home.monkeypatch
    if broken == "house_down":
        home.w.fake.fail = {"/api/states": 500}
    elif broken == "registry":
        m.setattr(registry_mod, "load_identity", lambda conn, *, deadline=None: None)
    elif broken == "settings":
        m.setattr(ids, "household", lambda: (_ for _ in ()).throw(RuntimeError("db")))
    elif broken == "log":
        m.setattr(identity_log, "_insert", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    claim = home.room.claim(observed_at="not a time") if broken == "claim_time" else ...
    speech, _ = home.ask_private(claim=claim)
    assert speech and "4711" not in speech and home.reads == []


def test_house_commands_stay_the_households(home):
    """An identified member's command runs under the speakers' own Ask/Do setting and log."""
    home.link()
    home.say("light on", [LLMToolCall("c", "house_act", ACT)], "Done.")
    assert len(home.w.fake.posts) == 1
    sql = "SELECT count(*) AS n FROM action_log WHERE user_id = %s AND action_type = 'house_act'"
    assert home.ms.fetch_one(sql, (SPEAKER_USER_ID,))["n"] >= 1
    assert home.ms.fetch_one(sql, (home.anna,))["n"] == 0


def test_a_command_after_a_private_read_asks_a_phone_without_the_sentence(home):
    home.link()
    home.monkeypatch.setattr(turn.requests_mod, "_notify", lambda *a: 1)
    home.say(
        "read my notes about the biopsy and turn on the light",
        [LLMToolCall("c1", "search_files", {"query": "biopsy"})],
        [LLMToolCall("c2", "house_act", ACT)],
        "ok",
    )
    row = home.ms.fetch_one("SELECT utterance, action_words FROM speaker_requests")
    assert row["utterance"] is None and row["action_words"]
    assert home.w.fake.posts == []


@pytest.mark.parametrize("switch", [ANNA["switch"], "switch.anna_enrollment"])
def test_nobody_can_enrol_a_voice_by_asking(home, switch):
    from services.house import off_limits
    from services.house.off_limits import EntityFacts

    platform = "voxprint" if switch == ANNA["switch"] else None
    facts = {switch: EntityFacts(switch, "switch", "Anna learn", platform=platform)}
    call = off_limits.call_for("turn_on", [switch])
    assert off_limits.check(call, facts).reason == "off_limits"


def test_a_visitor_cannot_ask_whose_voice_is_being_learned():
    from services.house.names import EntityRef
    from services.house.service import speaker_readable

    ref = EntityRef("switch.anna_enrollment", "Anna enrollment", "switch", None, 1)
    assert not speaker_readable(ref, frozenset())


# -- earlier chats ------------------------------------------------------------------------------


def test_recall_uses_the_chats_a_member_would_see_in_chat(home, monkeypatch):
    from models.memory import ContextHit

    from services import memory

    home.link()
    seen = {}

    def retrieve(question, limit, user_id, *, boundary):
        seen.update(user_id=user_id, mode=boundary.mode)
        return [ContextHit(session_id="s", summary=SECRET, score=0.9)]

    monkeypatch.setattr(memory, "retrieve_context", retrieve)
    call = [LLMToolCall("c", "recall_chats", {"question": "boiler"})]
    speech, _ = home.say("what did I say?", call, lambda m: "4711" if SECRET in str(m) else "no")
    assert speech == "4711"
    assert seen == {"user_id": home.anna, "mode": "outside"}

    monkeypatch.setattr(memory, "retrieve_context", lambda *a, **k: 1 / 0)
    _, model = home.say("what did I say?", call, "I couldn't look that up.")
    assert "lookup_failed" in str(model.calls[-1])


# -- trial mode and going live ------------------------------------------------------------------


def test_trial_mode_decides_and_speaks_nothing_personal(home):
    home.link(live=False)
    speech, _ = home.ask_private()
    assert "4711" not in speech and home.reads == []
    (row,) = home.rows(home.anna)
    assert (row["reason"], row["live"]) == ("identified", False)


@pytest.mark.parametrize(
    "why", ["house_trial", "untested", "other_sensor", "speech_files", "unknown_files", "recording"]
)
def test_live_needs_the_house_the_speaker_and_no_speech_files(home, why):
    home.link()
    claim = ...
    if why == "house_trial":
        home.ms.execute("UPDATE speaker_identity_household SET trial_mode = TRUE")
    elif why == "untested":
        home.ms.execute("UPDATE house_speakers SET tested_at = NULL")
    elif why == "other_sensor":
        home.ms.execute("UPDATE house_speakers SET tested_voice_entity = 'sensor.old'")
    elif why == "speech_files":
        home.room.next_utterance()
        claim = home.room.claim(tts_disk_cache=True)
    elif why == "unknown_files":
        home.room.next_utterance()
        claim = home.room.claim(tts_disk_cache=...)
    elif why == "recording":
        ids.open_window(home.anna, "recording")
    speech, _ = home.ask_private(claim=claim, advance=claim is ...)
    assert "4711" not in speech and home.reads == []
    (row,) = home.rows()
    assert (row["reason"], row["live"]) == ("identified", False)
    assert row["test_run"] is (why == "recording")


def _good_trial(home, *, reviewed=20):
    home.link(live=False)
    home.ms.execute(
        "UPDATE speaker_member_identity SET trial_started_at = now() - interval '14 days 1 hour', "
        "owner_tests = %s::jsonb WHERE user_id = %s",
        (json.dumps(dict.fromkeys(ids.MEMBER_TESTS, True)), home.anna),
    )
    for _ in range(reviewed):
        home.ms.execute(
            "INSERT INTO speaker_identity_log "
            "(user_id, satellite_id, decision, reason, live, policy_version, review) "
            "VALUES (%s, %s, 'identified', 'identified', FALSE, 1, 'me')",
            (home.anna, SAT),
        )


def test_going_live_and_staying_live(home):
    _good_trial(home)
    assert ids.go_live(home.anna).live_since is not None
    for _ in range(2):  # an unreviewed live answer must not end live mode
        speech, _ = home.ask_private()
        assert speech == "It is 4711."


@pytest.mark.parametrize(
    ("change", "blocker"),
    [
        ("UPDATE speaker_member_identity SET trial_started_at = now() - interval '13 days'",
         "trial_days"),
        ("DELETE FROM speaker_identity_log WHERE id = (SELECT max(id) FROM speaker_identity_log)",
         "reviewed_rows"),
        ("UPDATE speaker_member_identity SET trial_failed_at = now()", "trial_failed"),
        ("UPDATE speaker_member_identity SET owner_tests = owner_tests - 'O2'", "test_O2"),
        ("UPDATE speaker_member_identity SET owner_tests = owner_tests - 'O3'", "test_O3"),
        ("UPDATE speaker_member_identity SET owner_tests = owner_tests - 'O5'", "test_O5"),
        ("UPDATE speaker_member_identity SET owner_tests = owner_tests - 'O6'", "test_O6"),
        ("UPDATE speaker_member_identity SET enabled = FALSE", "not_enabled"),
        ("INSERT INTO speaker_identity_log (user_id, satellite_id, decision, reason, live, "
         "policy_version) SELECT user_id, 'assist_satellite.kitchen', 'identified', 'identified', "
         "FALSE, 1 FROM speaker_member_identity", "unreviewed_rows"),
    ],
)  # fmt: skip
def test_each_missing_thing_alone_blocks_going_live(home, change, blocker):
    _good_trial(home)
    home.ms.execute(change)
    with pytest.raises(ids.Blocked) as exc:
        ids.go_live(home.anna)
    assert exc.value.blockers == [blocker]
    assert ids.get_member(home.anna).live_since is None


def test_recording_test_rows_are_no_evidence(home):
    _good_trial(home)
    home.ms.execute("UPDATE speaker_identity_log SET test_run = TRUE")
    assert ids.member_blockers(ids.get_member(home.anna)) == ["reviewed_rows"]


def test_the_supervised_window_speaks_and_closes(home):
    _good_trial(home)
    home.ms.execute("UPDATE speaker_member_identity SET owner_tests = '{\"O2\": true}'::jsonb")
    with pytest.raises(ids.Blocked) as exc:
        ids.open_window(home.anna, "live")
    assert exc.value.blockers == ["test_O3"]
    home.ms.execute(
        'UPDATE speaker_member_identity SET owner_tests = \'{"O2": true, "O3": true}\'::jsonb'
    )
    ids.open_window(home.anna, "live")
    assert home.ask_private()[0] == "It is 4711."
    home.ms.execute(
        "UPDATE speaker_member_identity SET test_window_until = now() - interval '1 second'"
    )
    assert "4711" not in home.ask_private()[0]


def test_the_house_switch_waits_for_each_thing(home):
    home.link(live=False)
    home.ms.execute("UPDATE speaker_identity_household SET trial_mode = TRUE")
    assert ids.house_blockers() == []
    home.ms.execute("UPDATE house_speakers SET tested_at = NULL")
    assert ids.house_blockers() == ["no_tested_speaker"]
    home.ms.execute("UPDATE house_speakers SET tested_at = now()")
    home.ms.execute("UPDATE speaker_identity_household SET last_tts_disk_cache = NULL")
    assert ids.house_blockers() == ["speech_files_kept"]
    home.ms.execute("UPDATE speaker_identity_household SET last_tts_disk_cache = FALSE")
    home.ms.execute("UPDATE speaker_member_identity SET trial_failed_at = now()")
    with pytest.raises(ids.Blocked) as exc:
        ids.put_household(voice_source="voxprint", trial_mode=False)
    assert exc.value.blockers == ["wrong_person"]
    assert ids.household().trial_mode is True


# -- the member's verdict -----------------------------------------------------------------------


def test_not_me_in_a_live_turn_puts_the_whole_house_back_in_trial(home):
    home.link()
    home.link(home.ben, BEN)
    home.ask_private()
    home.sent.clear()
    (row,) = home.rows(home.anna)
    assert identity_log.review(row["id"], home.anna, "not_me").review == "not_me"
    assert ids.household().trial_mode is True
    m = ids.get_member(home.anna)
    assert m.live_since is None and m.trial_failed_at is not None
    (note,) = home.sent
    assert note.user_id == home.anna  # the one admin
    assert note.notification_type is NotificationType.SPEAKER_WRONG_PERSON
    assert "4711" not in home.ask_private()[0]


def test_not_me_in_a_trial_stops_that_member_only(home):
    home.link(live=False)
    home.link(home.ben, BEN)
    home.ask_private()
    (row,) = home.rows(home.anna)
    identity_log.review(row["id"], home.anna, "not_me")
    assert ids.household().trial_mode is False
    assert ids.get_member(home.anna).trial_failed_at is not None
    assert ids.get_member(home.ben).live_since is not None


def test_only_the_member_can_review_a_row_and_test_needs_a_test_row(home):
    home.link()
    home.ask_private()
    (row,) = home.rows(home.anna)
    assert identity_log.review(row["id"], home.ben, "me") is None
    with pytest.raises(identity_log.NotATestRow):
        identity_log.review(row["id"], home.anna, "test")
    ids.open_window(home.anna, "recording")
    home.ask_private()
    last = home.rows(home.anna)[-1]
    assert identity_log.review(last["id"], home.anna, "test").review == "test"
    assert ids.household().trial_mode is False  # a recording that passes never blocks


# -- the voiceprint -----------------------------------------------------------------------------


def test_enrolling_again_needs_a_new_confirmation_and_ends_live(home):
    home.link()
    home.ms.execute(
        'UPDATE speaker_member_identity SET owner_tests = \'{"O2": true, "O3": true}\'::jsonb'
    )
    later = ENROLLED_AT + timedelta(days=1)
    home.room.next_utterance()
    claim = home.room.claim(enrolment_last_on={ANNA["voiceprint"]: iso(later)})
    assert "4711" not in home.ask_private(claim=claim, advance=False)[0]
    assert home.rows()[-1]["reason"] == "voiceprint_changed"
    assert ids.reported_enrolment(ANNA["voiceprint"]) == later
    assert ids.confirm_voiceprint(home.anna, count=35, enrolment_at=later) is True
    m = ids.get_member(home.anna)
    assert m.live_since is None and m.owner_tests["O2"] is False and m.owner_tests["O3"] is True
    assert m.trial_started_at is not None
    assert ids.confirm_voiceprint(home.anna, count=35, enrolment_at=later) is False


def test_a_report_counts_only_from_a_confirmed_reading_and_never_from_the_future(home):
    home.link()
    vp = ANNA["voiceprint"]
    home.room.next_utterance()
    lie = {vp: iso(home.room.now + timedelta(days=36500))}
    home.ask_private(claim=home.room.claim(enrolment_last_on=lie), advance=False)
    assert ids.reported_enrolment(vp) is None
    home.room.sat_state = "idle"  # not a voice turn: the claim is only a token holder's word
    home.ask_private()
    assert ids.reported_enrolment(vp) is None
    home.room.sat_state = "processing"
    home.ask_private()
    assert ids.reported_enrolment(vp) == ENROLLED_AT
    earlier = ENROLLED_AT - timedelta(days=5)
    home.room.next_utterance()
    home.ask_private(claim=home.room.claim(enrolment_last_on={vp: iso(earlier)}), advance=False)
    assert ids.reported_enrolment(vp) == earlier  # the latest report wins: nobody is locked out


# -- links --------------------------------------------------------------------------------------


def test_changing_a_link_turns_it_off_and_nobody_can_be_linked_twice(home):
    home.link()
    for field in ("person", "phone", "voiceprint"):
        mixed = {**BEN, field: ANNA[field]}
        with pytest.raises(ids.Taken) as exc:
            ids.link_member(home.ben, ha_person=mixed["person"], presence=mixed["phone"],
                            voiceprint=mixed["voiceprint"])  # fmt: skip
        assert exc.value.code == f"{field}_taken"
    before = ids.get_member(home.anna)
    same = ids.link_member(home.anna, ha_person=ANNA["person"], presence=ANNA["phone"],
                           voiceprint=ANNA["voiceprint"])  # fmt: skip
    assert same.enabled and same.confirmed_at == before.confirmed_at
    m = ids.link_member(home.anna, ha_person=ANNA["person"], presence="sensor.watch",
                        voiceprint=ANNA["voiceprint"])  # fmt: skip
    assert (m.enabled, m.live_since, m.trial_started_at, m.confirmed_at) == (
        False,
        None,
        None,
        None,
    )


def test_it_cannot_be_on_without_a_link_and_a_confirmed_voiceprint(home):
    with pytest.raises(ids.Blocked) as exc:
        ids.put_member(home.anna, enabled=True, notify=True, owner_tests={})
    assert exc.value.blockers == ["not_linked", "not_confirmed"]
    with pytest.raises(Exception, match="speaker_member_identity_enabled_needs_link"):
        home.ms.execute(
            "INSERT INTO speaker_member_identity (user_id, enabled) VALUES (%s, TRUE)",
            (home.anna,),
        )


def test_turning_it_off_stops_the_next_answer(home):
    home.link()
    ids.put_member(home.anna, enabled=False, notify=True, owner_tests={})
    assert "4711" not in home.ask_private()[0]
    (row,) = home.rows()
    assert (row["user_id"], row["reason"]) == (None, "not_opted_in")


def test_a_disabled_member_is_nobody(home):
    home.link()
    home.ms.execute("UPDATE users SET disabled = TRUE WHERE id = %s", (home.anna,))
    assert "4711" not in home.ask_private()[0]
    assert home.rows()[0]["reason"] == "account_disabled"


def test_with_no_voice_source_nothing_is_read_or_logged(home):
    home.link()
    home.ms.execute("UPDATE speaker_identity_household SET voice_source = 'none'")
    assert "4711" not in home.ask_private()[0]
    assert home.rows() == []


def test_another_voice_source_starts_every_trial_over(home):
    home.link()
    ids.put_household(voice_source="none", trial_mode=True)
    m = ids.get_member(home.anna)
    assert m.live_since is None and m.trial_days < 0.01


# -- the message, the log's end and deletion ----------------------------------------------------


def test_the_message_after_a_private_answer_says_nothing_of_it(home):
    home.link()
    home.say("tell me a joke", "Knock knock.")
    assert home.sent == []
    home.ask_private()
    (note,) = home.sent
    assert note.user_id == home.anna and "kitchen" in note.body
    assert "4711" not in note.body and "boiler" not in note.body
    home.say("and now a joke", "Knock knock.")  # after a private answer: nothing new was read
    assert len(home.sent) == 1
    ids.put_member(home.anna, enabled=True, notify=False, owner_tests={})
    home.ask_private()
    assert len(home.sent) == 1


def test_the_log_ends_after_thirty_days_and_unseen_evidence_restarts_the_trial(home):
    home.link(live=False)
    home.ask_private()
    home.ms.execute(
        "UPDATE speaker_member_identity SET trial_started_at = now() - interval '40 days'"
    )
    home.ms.execute("UPDATE speaker_identity_log SET created_at = now() - interval '31 days'")
    assert identity_log.list_for_member(home.anna, before=None, limit=10) == []
    assert identity_log.counts_for_admin() == {}
    identity_log.prune()
    assert home.rows() == []
    assert ids.get_member(home.anna).trial_days < 0.01


def test_the_log_has_no_column_for_words(home):
    cols = {
        r["column_name"]
        for r in home.ms.fetch_all(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'speaker_identity_log'"
        )
    }
    assert not cols & {"text", "question", "answer", "utterance", "content", "speech"}


def test_deleting_a_member_removes_everything_of_theirs(home):
    home.link()
    home.link(home.ben, BEN)
    home.ask_private()
    kept = "SELECT voiceprint_entity FROM speaker_identity_voiceprint"
    ids.record_report(
        {ANNA["voiceprint"]: ENROLLED_AT, BEN["voiceprint"]: ENROLLED_AT},
        False,
        ha_time=home.room.now,
    )
    assert len(home.ms.fetch_all(kept)) == 2
    speaker_settings.forget_member(home.ms, home.anna)
    assert [r["voiceprint_entity"] for r in home.ms.fetch_all(kept)] == [BEN["voiceprint"]]
    ids.link_member(home.ben, ha_person=None, presence=None, voiceprint=None)
    assert home.ms.fetch_all(kept) == []
    for table in ("speaker_member_identity", "speaker_identity_log", "speaker_messages"):
        n = home.ms.fetch_one(
            f"SELECT count(*) AS n FROM {table} WHERE user_id = %s",  # noqa: S608 - fixed names
            (home.anna,),
        )
        assert n["n"] == 0, table


def test_turning_it_off_ends_going_live(home):
    home.link()
    assert ids.get_member(home.anna).live_since is not None
    ids.put_member(home.anna, enabled=False, notify=True, owner_tests={})
    ids.put_member(home.anna, enabled=True, notify=True, owner_tests={})
    assert ids.get_member(home.anna).live_since is None
