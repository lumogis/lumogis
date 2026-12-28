# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Who is asking, against a real Home Assistant: the component's claim and Core's own reading
of the same utterance (LUM-1111).

Live: needs ``scripts/test-env.sh run --with home-assistant``. The voice and phone entities come
from a stand-in with the real unique ids (``docker/test-env/ha/custom_components/voxprint``);
the satellite, the registry, the state machine, the Date header and the component are the real
thing. What only the household's speakers can show is in the guide's tests.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import timedelta
from typing import Any

import httpx
import pytest
from models.speaker import SpeakerClaim
from services.house import registry
from services.house.connection import HomeAssistantConnection
from services.house.ha_client import HAClient
from services.speaker import identity
from services.speaker import signals
from tests.integration.test_ha_component_live import SATELLITE
from tests.integration.test_ha_component_live import Socket
from tests.integration.test_ha_component_live import _expose
from tests.integration.test_ha_component_live import _exposed_to_conversation
from tests.integration.test_ha_component_live import _fix_the_issue
from tests.integration.test_ha_component_live import _wait_issues
from tests.integration.test_ha_component_live import owner_ws  # noqa: F401 - fixture
from tests.integration.test_ha_component_live import stub  # noqa: F401 - fixture

from tests.integration import _ha_guard as guard

pytest_plugins = ["tests.integration._ha_fixtures"]

COUNT, SWITCH = "sensor.anna_voice_count", "switch.anna_learn"
PHONE, DISTANCE = "sensor.anna_phone_area", "sensor.anna_phone_how_far"


@pytest.fixture(autouse=True)
def _signals(ha):
    ha.post("/api/services/voxprint/test_prepare", json={}).raise_for_status()


def say(ha: httpx.Client, stub: httpx.Client, **data: Any) -> dict[str, Any]:  # noqa: F811
    """One utterance; the request body that reached Lumogis."""
    stub.post("/api/stub/reset")
    r = ha.post("/api/services/voxprint/test_say", json={"text": "what is new", **data}, timeout=20)
    assert r.status_code == 200, r.text
    (body,) = stub.get("/api/stub/requests").json()
    return body


def test_v1_a_voice_turn_carries_what_only_home_assistant_can_see(ha, stub):  # noqa: F811
    claim = say(ha, stub, score_after=0.0)["speaker_claim"]
    parsed = SpeakerClaim.model_validate(claim)  # every field fits Core's model
    assert set(claim) <= set(SpeakerClaim.model_fields)
    assert (parsed.speaker, parsed.ha_person, parsed.score) == ("Anna", "person.anna", 0.78)
    assert (parsed.runner_up_score, parsed.speech_seconds) == (0.41, 2.6)
    assert (parsed.source, parsed.voice_source_version) == ("voxprint", "0.1.1")
    assert parsed.satellite_id == SATELLITE and parsed.error is None
    assert parsed.listening_started_at < parsed.observed_at
    assert parsed.presence_alive_at >= parsed.observed_at - timedelta(seconds=5)
    assert list(parsed.enrolment_last_on) == [COUNT]


def test_v2_it_waits_for_a_late_score_and_no_longer_than_a_second_and_a_half(ha, stub):  # noqa: F811
    late = SpeakerClaim.model_validate(say(ha, stub, score_after=1.0)["speaker_claim"])
    assert late.speaker == "Anna" and 700 <= late.voice_wait_ms <= 1400
    missed = SpeakerClaim.model_validate(say(ha, stub, score_after=2.5)["speaker_claim"])
    assert missed.speaker is None and missed.error == "listening"
    assert 1400 <= missed.voice_wait_ms <= 2000


def test_v3_a_typed_question_carries_no_claim(ha, stub):  # noqa: F811
    assert "speaker_claim" not in say(ha, stub, user_id="0123456789abcdef0123456789abcdef")


def test_v4_learning_a_voice_is_remembered_until_the_next_time(ha, stub):  # noqa: F811
    def learned() -> datetime:
        claim = SpeakerClaim.model_validate(say(ha, stub)["speaker_claim"])
        return claim.enrolment_last_on[COUNT]

    first = learned()
    assert learned() == first
    ha.post("/api/services/voxprint/test_learn", json={}).raise_for_status()
    second = learned()
    assert second > first
    assert learned() == second


def test_v5_a_reload_of_the_component_keeps_watching(ha, stub):  # noqa: F811
    before = say(ha, stub)["speaker_claim"]["enrolment_last_on"]
    (entry,) = [
        e for e in ha.get("/api/config/config_entries/entry").json() if e["domain"] == "lumogis"
    ]
    ha.post(f"/api/config/config_entries/entry/{entry['entry_id']}/reload").raise_for_status()
    assert say(ha, stub)["speaker_claim"]["enrolment_last_on"] == before


def test_v6_repairs_warns_when_assist_can_operate_the_enrolment_switch(owner_ws: Socket, ha):  # noqa: F811
    """ "Turn on Anna learn" at a speaker would add a visitor's voice to Anna's voiceprint."""
    for entity_id in (SWITCH, PHONE):
        _expose(owner_ws, entity_id, True)
    try:

        def both_listed(found: list[dict[str, Any]]) -> bool:
            named = found[0]["translation_placeholders"]["entities"] if found else ""
            return SWITCH in named and PHONE in named

        assert both_listed(_wait_issues(owner_ws, both_listed))
        assert _fix_the_issue(ha)["type"] == "create_entry"
        assert _exposed_to_conversation(owner_ws, SWITCH) is False
        assert _wait_issues(owner_ws, lambda found: not found) == []
    finally:
        for entity_id in (SWITCH, PHONE):
            _expose(owner_ws, entity_id, False)


def _decide(body: dict[str, Any], *, area: str | None = None) -> str:
    """Core's half with the household's non-admin token: its own readings, then the decision."""
    conn = HomeAssistantConnection(guard.ha_url(), guard.ha_user_token())
    registry._clear()
    reg = registry.load_identity(conn)
    voice = signals.voice_sensor_for(reg, SATELLITE)
    e = signals.Entities(
        satellite=SATELLITE,
        voice=voice,
        voiceprint=COUNT,
        switch=signals.enrolment_switch_for(reg, COUNT),
        phone=PHONE,
        distance=signals.distance_sensor_for(reg, PHONE),
    )
    assert (e.switch, e.distance) == (SWITCH, DISTANCE)
    states, ha_time = HAClient(conn).raw_states(e.ids)
    claim = signals.claimed(SpeakerClaim.model_validate(body["speaker_claim"]))
    member = identity.Member(
        user_id="anna",
        active=True,
        opted_in=True,
        voiceprint_entity=COUNT,
        confirmed_count=35,
        confirmed_enrolment_at=claim.enrolment_last_on[COUNT],
    )
    return identity.decide(
        identity.Evidence(
            speaker_allows=True,
            satellite_id=SATELLITE,
            claim=claim,
            ha_time=ha_time,
            satellite_state=signals.satellite_state(states, SATELLITE),
            satellite_area=area or reg.area_of(SATELLITE),
            voice=signals.read_voice(states, e.voice),
            member=member,
            voiceprint=signals.read_voiceprint(states, reg, e),
            phone=signals.read_phone(states, e),
        )
    ).reason


def test_v7_core_reads_the_same_utterance_and_identifies(ha, stub):  # noqa: F811
    body = say(ha, stub, finish=False)
    assert _decide(body) == "identified"
    assert _decide(body, area="hallway") == "phone_elsewhere"
    ha.post("/api/services/voxprint/test_say", json={"text": "next"}).raise_for_status()
    assert _decide(body) in ("not_a_voice_turn", "reading_mismatch")  # the old claim is worthless


def test_v8_a_request_without_speech_is_not_identified(ha, stub):  # noqa: F811
    """No listening this time: the last utterance's start is older, and nothing is made up."""
    first = say(ha, stub, finish=False)["speaker_claim"]
    second = say(ha, stub, listen=False)["speaker_claim"]
    assert second["listening_started_at"] == first["listening_started_at"]


def test_v9_presence_counts_as_alive_only_while_it_reports(ha, stub):  # noqa: F811
    first = SpeakerClaim.model_validate(say(ha, stub)["speaker_claim"]).presence_alive_at
    time.sleep(0.3)
    # The same room and distance again: the state does not change, and it still counts.
    second = SpeakerClaim.model_validate(say(ha, stub)["speaker_claim"]).presence_alive_at
    assert second > first


def test_v10_two_requests_at_once_both_get_an_answer(ha, stub):  # noqa: F811
    stub.post("/api/stub/reset")
    with ThreadPoolExecutor(2) as pool:
        jobs = [
            pool.submit(
                ha.post, "/api/services/voxprint/test_say", json={"text": t, "score_after": 0.5}
            )
            for t in ("one", "two")
        ]
        assert [j.result().status_code for j in jobs] == [200, 200]
    assert len(stub.get("/api/stub/requests").json()) == 2
