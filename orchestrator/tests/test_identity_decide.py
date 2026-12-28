# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Who is asking at a speaker: each check alone refuses, and the readings are parsed as Home
Assistant shows them (LUM-1111).

Every case starts from evidence that passes and changes one thing, through the same parsing the
turn uses, so a reason code is never tested on a shape Home Assistant does not send.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from services.speaker import claims
from services.speaker import signals
from services.speaker.identity import Evidence
from services.speaker.identity import Member
from services.speaker.identity import decide
from tests._speaker_identity_house import ANNA
from tests._speaker_identity_house import BEN
from tests._speaker_identity_house import ENROLLED_AT
from tests._speaker_identity_house import SAT
from tests._speaker_identity_house import VOICE
from tests._speaker_identity_house import Room
from tests._speaker_identity_house import iso
from tests._speaker_identity_house import registry

ANNA_ID = "u-anna"


def evidence(room: Room, claim: dict | None = ..., reg=None, **changes) -> Evidence:
    reg = reg or registry()
    states = {s["entity_id"]: s for s in room.states()}
    raw = room.claim() if claim is ... else claim
    ents = signals.Entities(
        SAT,
        signals.voice_sensor_for(reg, SAT),
        ANNA["voiceprint"],
        signals.enrolment_switch_for(reg, ANNA["voiceprint"]),
        ANNA["phone"],
        signals.distance_sensor_for(reg, ANNA["phone"]),
    )
    e = Evidence(
        speaker_allows=True,
        satellite_id=SAT,
        claim=signals.claimed(claims.parse(raw)),
        ha_time=room.now,
        satellite_state=signals.satellite_state(states, SAT),
        satellite_area=reg.area_of(SAT),
        voice=signals.read_voice(states, ents.voice),
        member=Member(ANNA_ID, True, True, ANNA["voiceprint"], 35, ENROLLED_AT),
        voiceprint=signals.read_voiceprint(states, reg, ents),
        phone=signals.read_phone(states, ents),
    )
    return replace(e, **changes)


def reason(**room_changes) -> str:
    room = Room()
    for k, v in room_changes.items():
        setattr(room, k, v)
    return decide(evidence(room)).reason


def claim_reason(**changes) -> str:
    room = Room()
    return decide(evidence(room, room.claim(**changes))).reason


def test_voice_and_phone_together_identify_the_member():
    d = decide(evidence(Room()))
    assert d.identified and d.reason == "identified" and d.member_id == ANNA_ID


# -- the claim and the reading ------------------------------------------------------------------


def test_no_claim_or_a_malformed_one_identifies_nobody():
    assert decide(evidence(Room(), None)).reason == "no_claim"
    assert decide(evidence(Room(), {"score": "high"})).reason == "no_claim"
    assert decide(evidence(Room(), {})).reason == "voice_untested"


@pytest.mark.parametrize("version", ["0.1.2", "0.1", "", ...])
def test_an_untested_version_of_the_voice_add_on_identifies_nobody(version):
    assert claim_reason(voice_source_version=version) == "voice_untested"


def test_another_voice_source_identifies_nobody():
    assert claim_reason(source="somethingelse") == "voice_untested"


def test_a_speaker_with_personal_answers_off():
    assert decide(evidence(Room(), speaker_allows=False)).reason == "speaker_off"


def test_a_claim_about_another_satellite():
    assert claim_reason(satellite_id="assist_satellite.bedroom") == "unknown_satellite"
    assert claim_reason(satellite_id=...) == "unknown_satellite"


def test_a_satellite_without_a_voice_sensor():
    assert decide(evidence(Room(), voice=None)).reason == "unknown_satellite"


def test_no_clock_from_home_assistant():
    assert decide(evidence(Room(), ha_time=None)).reason == "ha_unreachable"


@pytest.mark.parametrize(
    "code",
    ["no_utterance", "listening", "not_captured", "too_short", "not_enrolled", "ambiguous",
     "app_unavailable", "app_timeout", "model_mismatch", "bad_response"],
)  # fmt: skip
def test_every_voxprint_error(code):
    assert reason(error=code) == f"voice_error:{code}"


def test_an_unknown_error_text_never_reaches_the_reason():
    assert reason(error="Anna said her PIN is 1234") == "voice_error:other"
    assert reason(error=7) == "voice_error:other"


@pytest.mark.parametrize("state", ["idle", "listening", "responding", "unavailable"])
def test_only_a_speaker_that_is_processing_audio(state):
    assert reason(sat_state=state) == "not_a_voice_turn"


def test_the_claimed_reading_must_be_the_one_core_sees():
    room = Room()
    off = iso(room.heard_at - timedelta(milliseconds=1))
    assert claim_reason(observed_at=off) == "reading_mismatch"
    assert claim_reason(observed_at=...) == "reading_mismatch"


def test_a_reading_from_before_this_utterance():
    room = Room()
    assert claim_reason(listening_started_at=iso(room.heard_at)) == "reading_mismatch"
    assert claim_reason(listening_started_at=iso(room.now)) == "reading_mismatch"
    assert claim_reason(listening_started_at=...) == "reading_mismatch"


@pytest.mark.parametrize(("age", "ok"), [(10.0, True), (10.1, False), (-1.0, True), (-1.1, False)])
def test_a_voice_reading_is_at_most_ten_seconds_old(age, ok):
    room = Room()
    e = evidence(room, ha_time=room.heard_at + timedelta(seconds=age))
    e = replace(e, claim=replace(e.claim, presence_alive_at=e.ha_time))
    assert decide(e).reason == ("identified" if ok else "stale_voice")


# -- who the voice is ---------------------------------------------------------------------------


def test_an_unknown_voice_or_person():
    assert reason(speaker=None) == "unknown_voice"
    assert decide(evidence(Room(), member=None)).reason == "unknown_voice"


def test_a_disabled_account_and_a_member_who_did_not_turn_it_on():
    m = evidence(Room()).member
    off = decide(evidence(Room(), member=replace(m, active=False)))
    out = decide(evidence(Room(), member=replace(m, opted_in=False)))
    assert (off.reason, off.member_id) == ("account_disabled", None)
    assert (out.reason, out.member_id) == ("not_opted_in", None)


@pytest.mark.parametrize(("seconds", "ok"), [(2.0, True), (1.99, False)])
def test_speech_long_enough(seconds, ok):
    assert reason(speech_s=seconds) == ("identified" if ok else "short_speech")


@pytest.mark.parametrize(("score", "ok"), [(0.60, True), (0.599, False), (1.01, False)])
def test_score_high_enough(score, ok):
    assert reason(scores={"Anna": score, "Ben": 0.1}) == ("identified" if ok else "low_score")


@pytest.mark.parametrize(("second", "ok"), [(0.60, True), (0.601, False), (0.9, False)])
def test_a_clear_lead_over_the_next_voice(second, ok):
    assert reason(scores={"Anna": 0.70, "Ben": second}) == ("identified" if ok else "close_second")


def test_one_enrolled_voice_has_no_runner_up_to_beat():
    assert reason(scores={"Anna": 0.61}) == "identified"
    assert reason(scores={}) == "low_score"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "0.9", None])
def test_a_value_that_is_not_a_number_fails_its_check(bad):
    assert reason(scores={"Anna": bad, "Ben": 0.1}) == "low_score"
    assert reason(scores={"Anna": 0.9, "Ben": bad}) == "close_second"
    assert reason(speech_s=bad) == "short_speech"


# -- the voiceprint -----------------------------------------------------------------------------


def test_the_named_voice_must_be_the_linked_voiceprint():
    m = evidence(Room()).member
    e = evidence(Room())
    swapped = replace(e, voiceprint=replace(e.voiceprint, name="Ben"), member=m)
    assert decide(swapped).reason == "voiceprint_mismatch"


def test_two_voiceprints_with_one_name_identify_nobody():
    reg = registry()
    same = replace(reg, device_names={**reg.device_names, "dev-vp-ben": "Anna"})
    assert decide(evidence(Room(), reg=same)).reason == "voiceprint_mismatch"


@pytest.mark.parametrize("state", ["on", "unavailable", "unknown"])
def test_enrolment_must_be_known_to_be_off(state):
    assert reason(enrolling={"Anna": state, "Ben": "off"}) == "enrolling"


def test_a_changed_voiceprint():
    assert reason(count={"Anna": "36", "Ben": "40"}) == "voiceprint_changed"
    assert reason(count={"Anna": "unknown", "Ben": "40"}) == "voiceprint_changed"


def test_a_full_voiceprint_that_was_enrolled_again_is_noticed():
    """The count stops at 150 while new samples replace old ones, so only the time shows it."""
    later = {ANNA["voiceprint"]: iso(ENROLLED_AT + timedelta(seconds=1))}
    assert claim_reason(enrolment_last_on=later) == "voiceprint_changed"


@pytest.mark.parametrize("report", [{}, {BEN["voiceprint"]: iso(ENROLLED_AT)}, ...])
def test_an_enrolment_nobody_watched_is_not_an_unchanged_one(report):
    assert claim_reason(enrolment_last_on=report) == "voiceprint_changed"
    room = Room()
    e = evidence(room, room.claim(enrolment_last_on=report))
    e = replace(e, member=replace(e.member, confirmed_enrolment_at=None))
    assert decide(e).reason == "voiceprint_changed"


# -- the phone ----------------------------------------------------------------------------------


def test_the_phone_must_be_in_the_speakers_room():
    assert reason(areas={"Anna": "hall", "Ben": "kitchen"}) == "phone_elsewhere"
    assert reason(areas={"Anna": None, "Ben": "kitchen"}) == "phone_unknown"
    assert decide(evidence(Room(), satellite_area=None)).reason == "no_speaker_area"


@pytest.mark.parametrize(("metres", "ok"), [("4.0", True), ("4.1", False), ("unknown", False)])
def test_the_phone_must_be_near(metres, ok):
    got = reason(distance={"Anna": metres, "Ben": "1"})
    assert got == ("identified" if ok else "phone_too_far")


def test_a_house_that_shows_feet():
    assert reason(unit="ft", distance={"Anna": "13.0", "Ben": "1"}) == "identified"  # 3.96 m
    assert reason(unit="ft", distance={"Anna": "13.2", "Ben": "1"}) == "phone_too_far"
    assert reason(unit="furlong") == "phone_too_far"


def test_a_phone_reading_nobody_refreshed():
    room = Room()
    old = iso(room.now - timedelta(seconds=10.1))
    assert claim_reason(presence_alive_at=old) == "phone_unknown"
    assert claim_reason(presence_alive_at=...) == "phone_unknown"


# -- pairing ------------------------------------------------------------------------------------


def test_pairing_goes_by_unique_id_not_by_name():
    reg = registry()
    assert signals.voice_sensor_for(reg, SAT) == VOICE
    assert signals.voice_sensor_for(reg, "assist_satellite.bedroom") is None
    assert signals.voice_sensor_for(reg, "assist_satellite.unknown") is None
    # Each receiver's own distance sensor also ends in _range; only the phone's own one counts.
    assert signals.distance_sensor_for(reg, ANNA["phone"]) == ANNA["distance"]
    assert [p.entity_id for p in signals.phones(reg)] == [ANNA["phone"], BEN["phone"]]
    assert signals.enrolment_switch_for(reg, ANNA["voiceprint"]) == ANNA["switch"]
    assert signals.enrolment_switch_for(reg, ANNA["phone"]) is None


def test_two_voice_sensors_for_one_speaker_are_none():
    reg = registry()
    twin = replace(reg.entry(VOICE), entity_id="sensor.other", unique_id="other-satreg1")
    assert signals.voice_sensor_for(replace(reg, entries=(*reg.entries, twin)), SAT) is None
