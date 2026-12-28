# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The tools only a Home Assistant speaker turn has (LUM-907, LUM-1120, LUM-1111).

``house_act`` operates one ordinary device through the one checked write path
(``services.house.ha_write``); ``ask_in_lumogis`` makes Core speak one fixed sentence for anything
Lumogis knows, when nobody is identified. ``recall_chats`` is for an identified member only: it
returns what their Lumogis chat would have looked up from earlier chats. All are found only on the
``ha_endpoint`` surface (``services.tools._lookup``), so a model that names them in Lumogis Web
chat gets "Unknown tool".

The results of the first two are fixed Core sentences built from Core words and entity ids matching
``^[a-z0-9_]+\\.[a-z0-9_]+$``, never a friendly name, so they are not outside text
(``ToolSpec.result_is_core_text``).
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from models.tool_spec import ToolSpec
from services.house import ha_write
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.errors import HouseWriteError
from services.house.off_limits import ACTION_DOMAINS
from services.speaker import SAY_ASK_IN_LUMOGIS
from services.speaker import SAY_NOT_DONE
from services.speaker import SPEAKER_USER_ID
from services.speaker import is_speaker
from services.tools import _house_available

_log = logging.getLogger(__name__)

# An identified member's turn (LUM-1111) runs as the member's own user_id with the second list.
# Never add a knowledge tool to the first: it would run as ha-speakers for anyone in the room.
SPEAKER_TOOL_NAMES = frozenset({"house_state", "house_timeline", "house_act", "ask_in_lumogis"})
# Explicit and read-only apart from house_act: nothing here sends, writes or deletes.
IDENTIFIED_TOOL_NAMES = frozenset(
    {
        "house_state",
        "house_timeline",
        "house_act",
        "search_files",
        "read_file",
        "query_entity",
        "query_graph",
        "recall_chats",
    }
)
_ACTIONS = tuple(ACTION_DOMAINS)


@dataclass
class SpeakerTurnContext:
    """What the speaker-only tools may know about the turn they run in."""

    token_id: str
    conversation_id: str  # Lumogis's copy of the voice conversation
    utterance: str
    satellite_id: str | None
    area_id: str | None
    deadline: float  # time.monotonic(): past it nothing is sent (D-L)
    forced_requests: int = field(default=0)  # approvals asked for this turn (at most one)
    too_late: bool = field(default=False)  # a call was refused because the deadline had passed
    ask_in_lumogis: bool = field(default=False)  # the model called ask_in_lumogis
    personal_read: bool = field(default=False)  # speaker house read: only personal things
    house_answered: bool = field(default=False)  # speaker house read: not personal-only
    act_words: list[str] = field(default_factory=list)  # Core sentences for this turn's commands
    identified: bool = field(default=False)  # LUM-1111: the turn runs as a member
    acted: bool = field(default=False)  # a device was operated
    asked_phone: bool = field(default=False)  # an approval went to a phone
    refused: bool = field(default=False)  # a command, or part of one, was not done

    @property
    def says_ask_in_lumogis(self) -> bool:
        """The turn speaks the fixed sentence instead of the model's text.

        A turn that read the front door and "Thomas" in the same round behaves like one mixed
        call: the model's answer is spoken, not discarded. The loop stops after the round, so a
        personal-only read in round one ends the turn before a later round could read the door
        (it fails safe: the person hears the sentence and asks again)."""
        return self.ask_in_lumogis or (self.personal_read and not self.house_answered)


CURRENT_TURN: ContextVar[SpeakerTurnContext | None] = ContextVar("speaker_turn", default=None)


def add_act_words(ctx: SpeakerTurnContext, words: str) -> None:
    """Remember one Core sentence for the turn; a repeat of the last one is not heard twice."""
    if words and not (ctx.act_words and ctx.act_words[-1] == words):
        ctx.act_words.append(words)


def add_refusal(ctx: SpeakerTurnContext, words: str) -> None:
    """The sentence for a command that was not done: refusal, "which one" or failure."""
    ctx.refused = True
    add_act_words(ctx, words)


def note_house_read(personal_only: bool) -> None:
    """A speaker-view house read finished; ``personal_only`` = it found only personal things."""
    ctx = CURRENT_TURN.get()
    if ctx is None:
        return
    if personal_only:
        ctx.personal_read = True
    else:
        ctx.house_answered = True


def _json(**kw: Any) -> str:
    return json.dumps(kw)


def _not_done(reason: str, words: str | None = None) -> str:
    return _json(not_done=True, reason=reason, **({"words": words} if words else {}))


def validate_act_args(args: Any) -> bool:
    """The loop checks only that required keys are present; types and ranges are ours."""
    if not isinstance(args, dict):
        return False
    entity, action, room, value = (args.get(k) for k in ("entity", "action", "room", "value"))
    if not isinstance(entity, str) or not 1 <= len(entity) <= 80:
        return False
    if not isinstance(action, str) or action not in _ACTIONS:
        return False
    if room is not None and (not isinstance(room, str) or len(room) > 60):
        return False
    if value is not None:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            return False
    return True


def house_error_reason(exc: Exception) -> str:
    """The fixed reason word for an exception from the house layer."""
    if isinstance(exc, HouseBusy):
        return "house_busy"
    if isinstance(exc, HouseNotConnected):
        return "house_off"
    if isinstance(exc, (HouseReadError, HouseWriteError)):
        return "house_unreachable"
    return "unavailable"


def _too_late(ctx: SpeakerTurnContext) -> bool:
    return time.monotonic() >= ctx.deadline


def _house_act(input_: dict, *, user_id: str) -> str:
    ctx = CURRENT_TURN.get()
    if ctx is None:
        return json.dumps({"error": "speaker_only"})
    if not validate_act_args(input_):
        add_refusal(ctx, SAY_NOT_DONE)
        return _not_done("bad_arguments")
    if _too_late(ctx):
        ctx.too_late = True
        return _not_done("too_late")
    value = input_.get("value")
    try:
        result = ha_write.act(
            input_["entity"],
            input_["action"],
            None if value is None else float(value),
            room=input_.get("room"),
            area_hint=ctx.area_id,
            deadline=ctx.deadline,
        )
    except Exception as exc:  # noqa: BLE001 - every failure becomes a fixed reason word
        _log.info("house_act failed: %s", type(exc).__name__)
        add_refusal(ctx, SAY_NOT_DONE)
        return _not_done(house_error_reason(exc))
    if result.ok:
        ctx.acted = True
        add_act_words(ctx, result.words or SAY_NOT_DONE)
        return _json(done=True, words=result.words)
    if result.refusal is not None:
        add_refusal(ctx, result.words or SAY_NOT_DONE)
        return _not_done(result.refusal.reason, result.words)
    add_refusal(ctx, SAY_NOT_DONE)
    return _not_done("which_one", result.words)


def _ask_in_lumogis(input_: dict, *, user_id: str) -> str:
    del input_  # no arguments: the model never chooses what is said
    ctx = CURRENT_TURN.get()
    if ctx is None:
        return json.dumps({"error": "speaker_only"})
    ctx.ask_in_lumogis = True
    return _json(said=True, words=SAY_ASK_IN_LUMOGIS)


RECALL_LIMIT = 3


def _recall_chats(input_: dict, *, user_id: str) -> str:
    """The member's own earlier chats about the question, as chat itself would look them up."""
    from auth import UserContext

    from services import memory
    from services import projects

    ctx = CURRENT_TURN.get()
    if ctx is None or not ctx.identified or is_speaker(user_id):
        return json.dumps({"error": "not_identified"})
    question = input_.get("question") if isinstance(input_, dict) else None
    if not isinstance(question, str) or not question.strip():
        return json.dumps({"error": "bad_arguments", "detail": "question must be text"})
    try:
        # The boundary leaves out project chats, exactly as a chat outside a project does.
        hits = memory.retrieve_context(
            question[:500],
            limit=RECALL_LIMIT,
            user_id=user_id,
            boundary=projects.recall_boundary(UserContext(user_id=user_id), None),
        )
    except Exception as exc:  # noqa: BLE001 - the model says it could not look it up
        _log.warning("recall_chats failed: %s", type(exc).__name__)
        return json.dumps({"error": "lookup_failed"})
    return json.dumps({"earlier_chats": [h.summary for h in hits if h.summary.strip()]})


_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

SPEAKER_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="house_act",
        connector="homeassistant",
        action_type="house_act",
        is_write=True,
        definition={
            "name": "house_act",
            "description": (
                "Operate one ordinary device in the home through Home Assistant: lights, "
                "switches, fans, heating, blinds, media players, vacuums. Name the device as the "
                "person said it. Locks, the alarm, garages and gates can never be operated."
            ),
            "parameters": {
                "type": "object",
                "required": ["entity", "action"],
                "properties": {
                    "entity": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "The device, e.g. 'kitchen light'.",
                    },
                    "action": {"type": "string", "enum": list(_ACTIONS)},
                    "value": {
                        "type": "number",
                        "description": (
                            "Brightness or fan speed or volume in percent, or temperature in "
                            "the home's own unit."
                        ),
                    },
                    "room": {
                        "type": "string",
                        "maxLength": 60,
                        "description": "Optional room name.",
                    },
                },
            },
        },
        handler=_house_act,
        available=_house_available,
        unavailable_reason="Home Assistant is not connected",
        arg_policy={
            "entity": "closed_set",
            "action": "closed_set",
            "value": "closed_set",
            "room": "closed_set",
        },
        result_is_core_text=True,
        runs_as=SPEAKER_USER_ID,
    ),
    ToolSpec(
        name="ask_in_lumogis",
        connector="speaker",
        action_type="ask_in_lumogis",
        is_write=False,
        definition={
            "name": "ask_in_lumogis",
            "description": (
                "Call this when the question needs documents, mail, notes, calendars, "
                "reminders, people, who is home, the cameras, or anything else Lumogis "
                "knows about the household, and nothing in it is about a device. "
                "Takes no arguments. Lumogis then tells the person where to ask."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
        handler=_ask_in_lumogis,
        result_is_core_text=True,
    ),
    ToolSpec(
        name="recall_chats",
        connector="lumogis-memory",
        action_type="recall_chats",
        is_write=False,
        definition={
            "name": "recall_chats",
            "description": (
                "What the person talked about with Lumogis before: short summaries of their "
                "earlier chats about a question. Use it for things they told you or asked "
                "before, such as plans, preferences and decisions."
            ),
            "parameters": {
                "type": "object",
                "required": ["question"],
                "properties": {"question": {"type": "string", "maxLength": 500}},
            },
        },
        handler=_recall_chats,
    ),
)
