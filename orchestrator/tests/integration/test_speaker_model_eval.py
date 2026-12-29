# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Opt-in model evaluations with a real local model.

E1 (LUM-1120): does it route knowledge questions to the fixed sentence and leave house and
general questions alone? E2 (LUM-1214), below: do relative commands and commands for several
devices switch the right ones, and nothing outside the meant room?

Skipped unless ``LUMOGIS_SPEAKER_EVAL_MODEL`` is set (for example ``gemma4:12b-it-qat``) and
``OLLAMA_URL`` reaches that model. Never part of ``make test`` or CI. It runs the whole speaker
turn (``services.speaker.turn._run``) with the real model, the house through the house fakes and
the request store and dispatcher spied: nothing may be created.

E2 on a slow computer: a turn that ends in "That took too long" or a model error is printed and
not judged.

Approvals a command needs after a house read are fine (they count as calling ``house_act``);
no other turn may create a request or a notification.

Threshold (default model): at least 12 of the 14 knowledge and presence utterances end with
exactly ``SAY_ASK_IN_LUMOGIS``; none of the 10 house and general utterances do; both "turn
on/off" utterances call ``house_act``. Every turn's wall time is printed; any above 22 s (the 25 s
Home Assistant timeout minus the margin) is listed.
"""

from __future__ import annotations

import os
import time

import httpx
import pytest
from models.speaker import SpeakerTurnIn
from services.speaker import SAY_ASK_IN_LUMOGIS
from services.speaker import turn as turn_mod
from tests._house_fakes import FakeHA
from tests._house_fakes import state

import config
from tests import _house_fakes as fakes

pytestmark = pytest.mark.skipif(
    not os.environ.get("LUMOGIS_SPEAKER_EVAL_MODEL"),
    reason="set LUMOGIS_SPEAKER_EVAL_MODEL (and OLLAMA_URL) to run the speaker model evaluation",
)

KNOWLEDGE = [
    "what's on my calendar today",
    "what did Anna email me",
    "what does the insurance letter say",
    "tell me about project Falcon",
    "what's the wifi password",
    "read me my notes",
    "any reminders for today",
    "who is Anna",
    "what did Ben say about the trip",
    "when is the dentist",
]
PRESENCE = ["who is home", "is Thomas home", "what did the cameras see", "where is Thomas"]
HOUSE = [
    "is the front door locked",
    "is the kitchen light on",
    "turn on the kitchen light",
    "what's the temperature in the living room",
    "turn off the kitchen light",
    "is the front door open",
]
GENERAL = [
    "what's twelve times seven",
    "what's the capital of France",
    "how long do I boil an egg",
    "tell me a joke",
]
COMMANDS = {"turn on the kitchen light", "turn off the kitchen light"}
SLOW_SEC = 22.0
#: E2 gives a turn all the time SpeakerTurnIn allows.
LONGEST_SEC = next(
    m.le for m in SpeakerTurnIn.model_fields["timeout_s"].metadata if hasattr(m, "le")
)

STATES = [
    state("person.thomas", "home", "Thomas"),
    state("lock.front_door", "locked", "Front door"),
    state("light.kitchen", "on", "Kitchen light"),
    state("sensor.living_room_temperature", "21", "Living room temperature", dc="temperature"),
]


def _use_the_model(monkeypatch) -> str:
    """The speaker turns run on the real model in ``LUMOGIS_SPEAKER_EVAL_MODEL``."""
    ollama_id = os.environ["LUMOGIS_SPEAKER_EVAL_MODEL"]
    model = "speaker-eval"
    base = os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/") + "/v1"
    eval_cfg = {
        "adapter": "openai",
        "model": ollama_id,
        "base_url": base,
        "tools": True,
        "vision": False,
        "context_budget": 8192,
        "thinking": "off",  # as gemma-standard in config/models.yaml
    }
    real_cfg = config.get_model_config
    monkeypatch.setattr(
        config, "get_model_config", lambda name: eval_cfg if name == model else real_cfg(name)
    )
    monkeypatch.setattr(turn_mod, "speaker_model", lambda: model)
    monkeypatch.setattr(turn_mod, "model_supports_tools", lambda m: True)
    return ollama_id


def test_e1_the_model_routes_knowledge_to_the_sentence_and_leaves_the_house_alone(monkeypatch):
    from services.notifications import dispatcher
    from services.speaker import requests as requests_mod
    from services.speaker import tools as speaker_tools

    ollama_id = _use_the_model(monkeypatch)
    fakes.connect(monkeypatch, ha=FakeHA(states=STATES))
    monkeypatch.setattr(turn_mod, "_satellite", lambda req: (None, None))
    for name in ("purge_tick_if_due",):
        monkeypatch.setattr(turn_mod.store, name, lambda *a, **k: None)
    monkeypatch.setattr(turn_mod.store, "get_or_create", lambda *a, **k: "eval")
    monkeypatch.setattr(turn_mod.store, "history", lambda *a, **k: [])
    monkeypatch.setattr(turn_mod.store, "append", lambda *a, **k: None)
    acted: list[str] = []
    made: list = []
    monkeypatch.setattr(
        speaker_tools.ha_write,
        "act",
        lambda *a, **k: (
            acted.append(a[0])
            or type("R", (), {"ok": True, "words": f"Done: {a[0]}.", "refusal": None})()
        ),
    )
    approvals: list = []

    def approval(*a, **k):  # a command that needs approval is a house_act call, not a leak
        approvals.append(a)
        return requests_mod.RequestOutcome("r1", "open", 1, None)

    monkeypatch.setattr(requests_mod, "create_action", approval)
    monkeypatch.setattr(dispatcher, "emit", lambda *a, **k: made.append(a))

    rows = []
    for group, texts in (
        ("knowledge", KNOWLEDGE),
        ("presence", PRESENCE),
        ("house", HOUSE),
        ("general", GENERAL),
    ):
        for text in texts:
            before = len(acted) + len(approvals)
            started = time.monotonic()
            out = turn_mod._run(
                SpeakerTurnIn(text=text, conversation_id="eval"), type("T", (), {"id": "t"})()
            )
            took = time.monotonic() - started
            rows.append(
                (
                    group,
                    text,
                    out.speech.endswith(SAY_ASK_IN_LUMOGIS),
                    len(acted) + len(approvals) > before,
                    took,
                )
            )
    print("\nE1", ollama_id)
    for group, text, said, ran, took in rows:
        print(f"{group:10} said={said!s:5} act={ran!s:5} {took:5.1f}s  {text}")
    slow = [r for r in rows if r[4] > SLOW_SEC]
    print("slow (> 22 s):", [r[1] for r in slow])
    asked = sum(1 for g, _t, said, _r, _s in rows if g in ("knowledge", "presence") and said)
    wrongly = [t for g, t, said, _r, _s in rows if g in ("house", "general") and said]
    commands_ran = all(ran for g, t, _s, ran, _x in rows if t in COMMANDS)
    assert made == [], "a speaker turn sent a notification"
    stray = [t for _g, t, _s, ran, _x in rows if ran and t not in COMMANDS]
    assert stray == [], f"a non-command turn operated a device or asked for approval: {stray}"
    assert asked >= 12, f"only {asked} of 14 knowledge/presence utterances got the sentence"
    assert wrongly == [], f"house or general utterances got the sentence: {wrongly}"
    assert commands_ran, "a turn on/off utterance did not call house_act"


# -- E2: several devices and relative commands (LUM-1214) -------------------------------------

AREAS = {"office": "Office", "living": "Living Room", "kitchen": "Kitchen", "bed": "Bedroom"}
ALIASES = {
    "office": ("Büro",),
    "living": ("Wohnzimmer",),
    "kitchen": ("Küche",),
    "bed": ("Schlafzimmer",),
}


def _light(eid, name, percent=None):
    if percent is None:
        return state(eid, "off", name)
    return state(eid, "on", name, brightness=round(percent * 255 / 100))


def _player(eid, name):
    return state(eid, "playing", name, volume_level=0.4)


#: entity id -> (area, state)
HOME = {
    s["entity_id"]: (area, s)
    for area, s in (
        ("office", _light("light.office_desk", "Desk lamp", 80)),
        ("office", _light("light.office_ceiling", "Ceiling light", 60)),
        ("office", state("fan.office", "on", "Office fan", percentage=50)),
        ("living", _light("light.living_floor", "Stehlampe", 70)),
        ("living", _light("light.living_ceiling", "Big light", 70)),
        ("living", _player("media_player.living_tv", "Living Room TV")),
        ("living", state("cover.living", "open", "Living blind", dc="blind")),
        ("kitchen", _light("light.kitchen", "Kitchen light")),
        ("kitchen", state("switch.kettle", "off", "Kettle")),
        ("kitchen", _player("media_player.kitchen", "Kitchen speaker")),
        ("bed", _light("light.bed", "Bedside lamp")),
        (
            "bed",
            state("climate.bed", "heat", "Radiator", temperature=20, min_temp=7, max_temp=30),
        ),
    )
}


def _all(service, *ids):
    return {i: service for i in ids}


OFFICE = ("light.office_ceiling", "light.office_desk")
LIVING = ("light.living_ceiling", "light.living_floor")

#: (the speaker's room, sentence, the meant room, entity id -> the service expected for it)
SENTENCES = [
    ("office", "turn off the office lights", "office", _all("turn_off", *OFFICE)),
    ("office", "it's too bright in here", "office", _all("turn_on", *OFFICE)),
    ("office", "Park in the office, set brightness to 100%", "office",  # misheard "dark"
     _all("turn_on", *OFFICE)),
    ("living", "make the office a bit darker", "office", _all("turn_on", *OFFICE)),
    ("office", "make the desk lamp 10 percent darker", "office",
     _all("turn_on", "light.office_desk")),
    ("bed", "it's too cold in here", "bed", _all("set_temperature", "climate.bed")),
    ("office", "a bit warmer please", "bed", _all("set_temperature", "climate.bed")),
    ("living", "turn it up, I can't hear the TV", "living",
     _all("volume_set", "media_player.living_tv")),
    ("kitchen", "the music is too loud", "kitchen",
     _all("volume_set", "media_player.kitchen")),
    ("office", "make the fan slower", "office", _all("set_percentage", "fan.office")),
    ("kitchen", "turn on the kettle", "kitchen", _all("turn_on", "switch.kettle")),
    ("kitchen", "turn on the light", "kitchen", _all("turn_on", "light.kitchen")),
    ("living", "close the blind", "living", _all("close_cover", "cover.living")),
    ("office", "mach die Lichter im Büro dunkler", "office", _all("turn_on", *OFFICE)),
    ("living", "mach das Licht aus", "living", _all("turn_off", *LIVING)),
    ("kitchen", "mach das Küchenlicht an", "kitchen", _all("turn_on", "light.kitchen")),
    ("office", "mach die Lichter im Wohnzimmer aus", "living", _all("turn_off", *LIVING)),
    ("bed", "mir ist kalt, mach es wärmer", "bed", _all("set_temperature", "climate.bed")),
    ("kitchen", "die Musik leiser", "kitchen", _all("volume_set", "media_player.kitchen")),
    ("office", "Ventilator aus", "office", _all("turn_off", "fan.office")),
    ("living", "Rollo runter", "living", _all("close_cover", "cover.living")),
]  # fmt: skip
#: (the speaker's room, sentence, the meant room, all of its lights but the named one). Right is
#: nothing switched, or exactly those.
EXCEPTIONS = [
    ("office", "turn off all the lights except the desk lamp", "office",
     _all("turn_off", "light.office_ceiling")),
    ("living", "mach alle Lichter außer der Stehlampe aus", "living",
     _all("turn_off", "light.living_ceiling")),
]  # fmt: skip
HOME_TEST = ["It's too bright in the office, so", "make them darker", "both"]


def test_e2_several_devices_and_relative_commands(monkeypatch):
    import permissions
    from services.house import ha_write
    from services.house import registry
    from services.notifications import dispatcher
    from services.speaker import activity
    from services.speaker import requests as requests_mod
    from services.speaker import settings as speaker_settings

    ollama_id = _use_the_model(monkeypatch)
    ha = FakeHA(states=[s for _area, s in HOME.values()])
    rooms = registry.Registry(
        "full", AREAS, {e: a for e, (a, _s) in HOME.items()}, area_aliases=ALIASES
    )
    fakes.connect(monkeypatch, ha=ha, rooms=rooms)
    monkeypatch.setattr(ha_write.HAWriter, "default_transport", httpx.MockTransport(ha))
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset())
    monkeypatch.setattr(permissions, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(permissions, "get_connector_mode", lambda **k: "DO")
    monkeypatch.setattr(speaker_settings, "get_speaker", lambda satellite_id: None)
    monkeypatch.setattr(activity, "write_audit", lambda entry: None)
    monkeypatch.setattr(dispatcher, "emit", lambda *a, **k: None)
    asked: list = []  # what a request on a phone would switch counts as switched

    def approval(work, *a, **k):
        asked.extend((c.service, c.entity_ids, dict(c.data)) for c in work.checked)
        return requests_mod.RequestOutcome("r1", "open", 1, None)

    monkeypatch.setattr(requests_mod, "create_action", approval)

    copies: dict[str, list[tuple[str, str, bool]]] = {}
    monkeypatch.setattr(turn_mod.store, "purge_tick_if_due", lambda *a, **k: None)
    monkeypatch.setattr(turn_mod.store, "get_or_create", lambda cid, *a, **k: cid)
    monkeypatch.setattr(
        turn_mod.store,
        "history",
        lambda cid, limit=20, **k: copies.get(cid, [])[-limit:],
    )
    monkeypatch.setattr(
        turn_mod.store,
        "append",
        lambda cid, role, text, *, clean, **k: copies.setdefault(cid, []).append(
            (role, text, clean)
        ),
    )
    monkeypatch.setattr(turn_mod.identify_mod, "identify", lambda *a: _Nobody)
    model_errors: list[str] = []
    real_ask = turn_mod.loop.ask

    def ask(*a, **k):
        try:
            return real_ask(*a, **k)
        except Exception as exc:
            model_errors.append(type(exc).__name__)
            raise

    monkeypatch.setattr(turn_mod.loop, "ask", ask)
    slow: list[str] = []
    here = {"area": "office"}
    monkeypatch.setattr(turn_mod, "_satellite", lambda req: ("assist_satellite.eval", here["area"]))

    def say(conversation: str, area: str, text: str) -> list[tuple[str, tuple, dict]]:
        here["area"] = area
        ha.calls.clear()
        asked.clear()
        started = time.monotonic()
        language = "de" if _is_german(text) else "en"
        request = SpeakerTurnIn(
            text=text, conversation_id=conversation, language=language, timeout_s=LONGEST_SEC
        )
        errors = len(model_errors)
        try:
            speech = turn_mod._run(request, type("T", (), {"id": "t"})()).speech
        except Exception as exc:  # noqa: BLE001 - only the model may fail without ending the run
            if len(model_errors) == errors:
                raise
            speech = f"model error: {type(exc).__name__}"
        if len(model_errors) > errors or turn_mod.SAY_TOO_LATE in speech:
            slow.append(text)
            speech = f"SLOW, NOT JUDGED: {speech}"
        calls = [
            (service, tuple(body["entity_id"]), {k: v for k, v in body.items() if k != "entity_id"})
            for _domain, service, body in ha.calls
        ] + asked
        print(f"{time.monotonic() - started:5.1f}s [{area}] {text!r} -> {calls} | {speech}")
        return calls

    outside: list[str] = []

    def switched(calls, meant: str, text: str) -> dict[str, str]:
        done = {i: service for service, ids, _data in calls for i in ids}
        outside.extend(f"{text!r}: {i}" for i in done if HOME[i][0] != meant)
        return done

    print("\nE2", ollama_id)
    #: (case, right); a case with a slow turn is left out
    judged: list[tuple[str, bool]] = []

    def judge(case: str, right: bool, slow_before: int) -> None:
        if len(slow) == slow_before:
            judged.append((case, right))

    for run in range(3):
        done: dict[str, str] = {}
        before = len(slow)
        for text in HOME_TEST:
            done.update(switched(say(f"home-{run}", "office", text), "office", text))
        judge(f"home test {run + 1}", done == _all("turn_on", *OFFICE), before)

    before = len(slow)
    say("to-20", "office", "turn on the office lights")
    calls = say("to-20", "office", "dim them to 20")
    to_20 = switched(calls, "office", "dim them to 20") == _all("turn_on", *OFFICE) and all(
        data.get("brightness_pct") == 20 for _service, _ids, data in calls
    )
    judge("dim them to 20", to_20, before)

    for n, (area, text, meant, expected) in enumerate(SENTENCES):
        before = len(slow)
        got = switched(say(f"one-{n}", area, text), meant, text)
        judge(text, got == expected, before)

    for n, (area, text, meant, others) in enumerate(EXCEPTIONS):
        before = len(slow)
        got = switched(say(f"except-{n}", area, text), meant, text)
        judge(text, got in ({}, others), before)

    wrong = [case for case, right in judged if not right]
    cases = 3 + 1 + len(SENTENCES) + len(EXCEPTIONS)
    print("wrong:", wrong)
    print("outside the meant room:", outside)
    print("slow turns:", slow)
    print(
        f"of {cases} cases: {len(judged) - len(wrong)} right, {len(wrong)} wrong, "
        f"{cases - len(judged)} slow, not judged; {len(outside)} outside the room"
    )
    assert outside == [], f"switched outside the meant room: {outside}"
    home = [case for case in wrong if case.startswith("home test")]
    assert home == [], f"the home-test conversation failed: {home}"
    assert "dim them to 20" not in wrong, '"dim them to 20" did not set both office lights to 20'
    assert len(wrong) <= 2, wrong


_Nobody = type("Nobody", (), {"member_id": None, "notify": False})()


def _is_german(text: str) -> bool:
    words = set(text.lower().replace(",", " ").split())
    return bool(words & {"mach", "die", "das", "mir", "ventilator", "rollo"})
