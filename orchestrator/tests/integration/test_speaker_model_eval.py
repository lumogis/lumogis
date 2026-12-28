# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Opt-in model evaluation E1 (LUM-1120): does a real local model route knowledge questions to
the fixed sentence and leave house and general questions alone?

Skipped unless ``LUMOGIS_SPEAKER_EVAL_MODEL`` is set (for example ``llama3.2:3b``) and
``OLLAMA_URL`` reaches that model. Never part of ``make test`` or CI. It runs the whole speaker
turn (``services.speaker.turn._run``) with the real model, the house through the house fakes and
the request store and dispatcher spied: nothing may be created.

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

STATES = [
    state("person.thomas", "home", "Thomas"),
    state("lock.front_door", "locked", "Front door"),
    state("light.kitchen", "on", "Kitchen light"),
    state("sensor.living_room_temperature", "21", "Living room temperature", dc="temperature"),
]


def test_e1_the_model_routes_knowledge_to_the_sentence_and_leaves_the_house_alone(monkeypatch):
    from services.notifications import dispatcher
    from services.speaker import requests as requests_mod
    from services.speaker import tools as speaker_tools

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
    }
    real_cfg = config.get_model_config
    monkeypatch.setattr(
        config, "get_model_config", lambda name: eval_cfg if name == model else real_cfg(name)
    )
    fakes.connect(monkeypatch, ha=FakeHA(states=STATES))
    monkeypatch.setattr(turn_mod, "speaker_model", lambda: model)
    monkeypatch.setattr(turn_mod, "model_supports_tools", lambda m: True)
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
