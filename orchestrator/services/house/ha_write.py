# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The only module that sends anything to Home Assistant (LUM-907).

Every request here is a ``POST /api/services/<domain>/<service>``. A call reaches
:meth:`HAWriter.post_service` only as a :class:`~services.house.off_limits.CheckedCall`, which
only :func:`~services.house.off_limits.check` can build, and ``check`` is fed entity facts read
fresh from Home Assistant at the moment of the call.

Three entry points share one pipeline:

* :func:`prepare` works out what a command would send: which devices (``targets``), which values
  (``steps``), each call checked. It never posts.
* :func:`recheck` and :func:`recheck_all` re-check stored calls (an approval, minutes later). They
  never re-resolve a name and never post.
* :func:`act` is ``prepare`` followed by the posts (:func:`run_calls`), under one write slot.

The slow loads (name index, room lists, temperature unit) happen **before** the one-slot write
semaphore is taken; the slot is held only for the fresh entity reads, the check and the post.
Writes are serialised on purpose: there is one Home Assistant writer.

NOTE: results the model sees are built from Core words and entity ids matching
``^[a-z0-9_]+\\.[a-z0-9_]+$``, never from a friendly name or anything Home Assistant returned.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace

import httpx
import settings_store
from services.capped_body import BodyDeadline
from services.capped_body import BodyTooLarge
from services.capped_body import read_capped_body
from services.house import connection
from services.house import names
from services.house import off_limits
from services.house import registry as registry_mod
from services.house import steps
from services.house import targets
from services.house._http import ha_http_client
from services.house.connection import HomeAssistantConnection
from services.house.errors import HouseReadError
from services.house.errors import HouseWriteError
from services.house.ha_client import HAClient
from services.house.off_limits import CallSpec
from services.house.off_limits import CheckedCall
from services.house.off_limits import EntityFacts
from services.house.off_limits import Refusal

import config

_log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024
_WRITE_READ_SEC = 8.0
_SAVE_READ_SEC = 15.0  # the component fetches, writes and reloads before it answers
_TICKET = re.compile(r"[A-Za-z0-9_-]{43}")
SAVE_RESULTS = frozenset(
    ("saved", "already", "no_ticket", "refused", "not_editable", "not_loaded", "failed")
)
PREPARE_DEADLINE_SEC = 12.0
OFF_LIMITS_SETTING = "house.off_limits_entities"
MAX_ADMIN_OFF_LIMITS = 200
MAX_WHICH_ONE = 5
MAX_NAMED = 4  # more devices than this are counted, not listed
_RETRY_MIN_SEC = 2.0  # less time left than this: no device is retried on its own
MAX_FACT_READS = 60

_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_PATH_PART = re.compile(r"[a-z0-9_]+")


@dataclass(frozen=True)
class WriteOutcome:
    """Home Assistant answered 2xx. ``changed`` is the length of the state list it returned."""

    status: int
    changed: int | None
    body: object = field(default=None, compare=False, repr=False)  # the parsed reply


@dataclass(frozen=True)
class LeftOut:
    """A device that is not switched, and why. No id: a part of a list that was not found."""

    entity_id: str | None
    reason: str


@dataclass(frozen=True)
class Work:
    """What one command comes to: the checked calls, what is left alone, or what to ask."""

    checked: tuple[CheckedCall, ...] = ()
    left_out: tuple[LeftOut, ...] = ()
    names: Mapping[str, str] = field(default_factory=dict)  # friendly names, never for a model
    picked: tuple[str, ...] = ()  # every device meant, also those off or at the limit
    choices: tuple[str, ...] = ()  # "which one": the ones offered
    refusal: Refusal | None = None  # set when there is nothing to send
    words: str = ""  # what would be done, the "which one" list, or ""

    @property
    def entity_ids(self) -> tuple[str, ...]:
        return tuple(i for c in self.checked for i in c.entity_ids)


@dataclass(frozen=True)
class Ran:
    """What became of the posts. ``failed`` was not done; ``unsure`` timed out after sending."""

    done: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    unsure: tuple[str, ...] = ()
    error: HouseWriteError | None = None  # to raise when nothing was done
    outcome: WriteOutcome | None = None


@dataclass(frozen=True)
class Prepared:
    """``checked`` set when the command is one call (``words`` = what would be done);
    ``refusal`` set; or ``checked`` and ``refusal`` both ``None``: ``words`` is the "which one"
    list, or what would be done by the several calls in ``work``."""

    checked: CheckedCall | None
    words: str
    refusal: Refusal | None = None
    work: Work = field(default_factory=Work, compare=False)


@dataclass(frozen=True)
class ActResult:
    ok: bool  # something was done
    entity_ids: tuple[str, ...]  # what was done
    words: str
    refusal: Refusal | None = None
    outcome: WriteOutcome | None = field(default=None, compare=False)
    done: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    unsure: tuple[str, ...] = ()
    left_out: tuple[LeftOut, ...] = ()
    names: Mapping[str, str] = field(default_factory=dict)
    picked: tuple[str, ...] = ()
    choices: tuple[str, ...] = ()
    calls: tuple[CallSpec, ...] = ()  # what was sent or tried


# -- Core vocabulary ------------------------------------------------------------------------

REFUSAL_WORDS: dict[str, str] = {
    "off_limits": "I'm not allowed to operate that.",
    "service_not_allowed": "I can't do that to that device.",
    "target_not_allowed": "I can't do that to that device.",
    "data_not_allowed": "That setting isn't allowed.",
    "too_many": "That's too many devices at once. Name a room.",
    "unknown_entity": "I couldn't find that device.",
    "group_unreadable": "I couldn't check everything in that group.",
    "say_which": "Which devices do you mean?",
    "offline": "That device is offline.",
    "is_off": "That's off already.",
    "at_limit": "That's as far as it goes.",
    "no_level": "I can't tell how it's set right now.",
}

# service -> (what would be done, what was done)
_VERBS: dict[str, tuple[str, str]] = {
    "turn_on": ("turn on", "turned on"),
    "turn_off": ("turn off", "turned off"),
    "open_cover": ("open", "opened"),
    "close_cover": ("close", "closed"),
    "stop_cover": ("stop", "stopped"),
    "media_play": ("play", "started playing"),
    "media_pause": ("pause", "paused"),
    "start": ("start", "started"),
    "return_to_base": ("send home", "sent home"),
    "set_percentage": ("set the speed of", "set the speed of"),
    "set_temperature": ("set the temperature of", "set the temperature of"),
    "volume_set": ("set the volume of", "set the volume of"),
}
_UNITS = {"brightness_pct": "percent", "percentage": "percent"}


def refusal_words(refusal: Refusal) -> str:
    return REFUSAL_WORDS.get(refusal.reason, REFUSAL_WORDS["service_not_allowed"])


def _safe_ids(ids: tuple[str, ...]) -> str:
    return ", ".join(i for i in ids if _ENTITY_ID.fullmatch(i))


def _verb(spec: CallSpec) -> tuple[str, str]:
    if spec.service == "turn_on" and "brightness_pct" in spec.data:
        return ("set the brightness of", "set the brightness of")
    return _VERBS.get(spec.service, ("change", "changed"))


def _to(spec: CallSpec) -> str:
    text = ""
    for key, value in spec.data.items():
        shown = round(value * 100) if key == "volume_level" else value
        unit = "percent" if key == "volume_level" else _UNITS.get(key)
        text += f" to {shown:g}" + (f" {unit}" if unit else "")
    return text


def words_for(spec: CallSpec, *, past: bool = False) -> str:
    """Core words for a call: ``turn off light.kitchen`` / ``turned off light.kitchen``."""
    return f"{_verb(spec)[past]} {_safe_ids(spec.entity_ids)}{_to(spec)}"


def change_for(spec: CallSpec) -> str:
    """What a call does to each of its devices: ``brightness to 50 percent``, ``turned off``."""
    what = {
        "brightness_pct": "brightness",
        "percentage": "speed",
        "temperature": "temperature",
        "volume_level": "volume",
    }
    key = next((k for k in spec.data if k in what), None)
    return f"{what[key]}{_to(spec)}" if key else _verb(spec)[True]


def words_for_calls(specs: Sequence[CallSpec], *, past: bool = False) -> str:
    """Core words for the calls of one command."""
    said: dict[str, list[tuple[str, str]]] = {}  # verb -> (device, value)
    for spec in specs:
        said.setdefault(_verb(spec)[past], []).extend((i, _to(spec)) for i in spec.entity_ids)
    total = sum(len(v) for v in said.values())
    if total > MAX_NAMED:
        verb = next(iter(said)) if len(said) == 1 else ("changed" if past else "change")
        values = {to for v in said.values() for _, to in v}
        return f"{verb} {total} devices{values.pop() if len(values) == 1 else ''}"
    parts = []
    for verb, devices in said.items():
        if len({to for _, to in devices}) == 1:
            parts.append(f"{verb} {_safe_ids(tuple(i for i, _ in devices))}{devices[0][1]}")
        else:
            parts.append(f"{verb} " + ", ".join(f"{_safe_ids((i,))}{to}" for i, to in devices))
    return ", ".join(parts)


def _listed(ids: Sequence[str]) -> str:
    text = _safe_ids(tuple(ids[:MAX_NAMED]))
    return f"{text} and {len(ids) - MAX_NAMED} more" if len(ids) > MAX_NAMED else text


def left_out_words(
    left_out: Sequence[LeftOut], failed: Sequence[str] = (), unsure: Sequence[str] = ()
) -> str:
    """What was not done, by entity id: the sentences said after the "Done"."""
    by: dict[str, list[str]] = {}
    for item in left_out:
        if item.entity_id is not None:
            reason = item.reason if item.reason in ("off_limits", "offline", "is_off") else "other"
            by.setdefault(reason, []).append(item.entity_id)
    said = []
    if ids := by.get("off_limits"):
        said.append(f"I'm not allowed to operate {_listed(ids)}.")
    if ids := by.get("offline"):
        said.append(f"{_listed(ids)} {'is' if len(ids) == 1 else 'are'} offline.")
    if ids := by.get("is_off"):
        said.append(f"{_listed(ids)} {'is' if len(ids) == 1 else 'are'} off already.")
    if ids := by.get("other"):
        said.append(f"I can't do that to {_listed(ids)}.")
    if failed:
        said.append(f"{_listed(failed)} didn't work.")
    if unsure:
        said.append(f"I'm not sure about {_listed(unsure)}.")
    if any(item.entity_id is None for item in left_out):
        said.append("I couldn't find one of them.")
    return " ".join(said)


def report(calls: Sequence[CallSpec], ran: Ran, left_out: Sequence[LeftOut] = ()) -> str:
    """What became of *calls*: the "Done", then what was not done."""
    sent = [
        CallSpec(c.domain, c.service, ids, c.data)
        for c in calls
        if (ids := tuple(i for i in c.entity_ids if i in ran.done))
    ]
    words = left_out_words(left_out, ran.failed, ran.unsure)
    if sent:
        words = f"Done: {words_for_calls(sent, past=True)}. {words}".rstrip()
    return words


# -- the writer -----------------------------------------------------------------------------


class HAWriter:
    """Posts checked service calls for one Home Assistant connection."""

    #: Tests set this (``httpx.MockTransport``) to reach every writer the module builds.
    default_transport: httpx.BaseTransport | None = None

    def __init__(
        self, conn: HomeAssistantConnection, *, transport: httpx.BaseTransport | None = None
    ):
        self._conn = conn
        self._transport = transport if transport is not None else type(self).default_transport

    def __repr__(self) -> str:  # never shows the token
        return "HAWriter(<redacted>)"

    def _post(
        self,
        domain: str,
        service: str,
        body: dict,
        *,
        deadline: float | None = None,
        query: Mapping[str, str] | None = None,
        read_sec: float = _WRITE_READ_SEC,
    ) -> WriteOutcome:
        if not (_PATH_PART.fullmatch(domain) and _PATH_PART.fullmatch(service)):
            raise HouseWriteError("rejected")
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining < 1.0:
            raise HouseWriteError("timeout")
        read = read_sec if remaining is None else max(0.5, min(read_sec, remaining))
        try:
            with ha_http_client(self._conn, read_timeout=read, transport=self._transport) as client:
                path = f"/api/services/{domain}/{service}"
                with client.stream("POST", path, json=body, params=query) as resp:
                    status = resp.status_code
                    if status in (401, 403):
                        raise HouseWriteError("auth")
                    if status in (400, 404):
                        raise HouseWriteError("rejected")
                    if not 200 <= status < 300:
                        raise HouseWriteError("unreachable")  # a redirect or a 5xx
                    changed: int | None = None
                    parsed: object = None
                    try:
                        parsed = json.loads(
                            read_capped_body(resp, max_bytes=MAX_BODY, deadline=deadline)
                        )
                        changed = len(parsed) if isinstance(parsed, list) else None
                    except (BodyTooLarge, BodyDeadline, ValueError, httpx.HTTPError):
                        changed = None  # a 2xx whose body we cannot read still counts as done
                    return WriteOutcome(status, changed, parsed)
        except HouseWriteError:
            raise
        except httpx.TimeoutException:
            raise HouseWriteError("timeout") from None
        except httpx.HTTPError as exc:
            _log.warning("house: a Home Assistant write failed (%s)", type(exc).__name__)
            raise HouseWriteError("unreachable") from None

    def post_service(self, checked: CheckedCall, *, deadline: float | None = None) -> WriteOutcome:
        """``POST /api/services/<domain>/<service>`` with ``{"entity_id": [...], **data}``."""
        if not isinstance(checked, CheckedCall):
            raise TypeError("post_service takes only a CheckedCall")
        body = {"entity_id": list(checked.entity_ids), **checked.data}
        return self._post(checked.domain, checked.service, body, deadline=deadline)

    def save_automation(self, ticket: str, *, deadline: float | None = None) -> str:
        """``lumogis.save_automation`` of Lumogis's own component: what became of it.

        Only the one-time number is sent, because every Home Assistant account may call a
        service; the component fetches the automation from Core. An answer that cannot be
        read is ``unreachable``: whether it was saved is not known.
        """
        if not _TICKET.fullmatch(ticket):
            raise HouseWriteError("rejected")
        out = self._post(
            "lumogis",
            "save_automation",
            {"ticket": ticket},
            deadline=deadline,
            query={"return_response": ""},
            read_sec=_SAVE_READ_SEC,
        )
        response = out.body.get("service_response") if isinstance(out.body, dict) else None
        result = response.get("result") if isinstance(response, dict) else None
        if not isinstance(result, str) or result not in SAVE_RESULTS:
            raise HouseWriteError("unreachable")
        return result


# -- loading --------------------------------------------------------------------------------


def admin_off_limits_ids() -> frozenset[str]:
    """The admin's own list (``house.off_limits_entities``, a JSON list of entity ids).

    Fails closed: an unreadable row raises, it never reads as "the list is empty".
    """
    try:
        raw = settings_store.get_setting(OFF_LIMITS_SETTING, config.get_metadata_store())
        if not raw:
            return frozenset()
        value = json.loads(raw)
    except Exception:  # noqa: BLE001 — the caller maps any read error to "house unreachable"
        raise HouseReadError("settings_unavailable") from None
    if not isinstance(value, list) or len(value) > MAX_ADMIN_OFF_LIMITS:
        raise HouseReadError("settings_unavailable")
    ids = [v.strip().lower() if isinstance(v, str) else None for v in value]
    if not all(i and _ENTITY_ID.fullmatch(i) for i in ids):
        raise HouseReadError("settings_unavailable")  # a typo must not read as "protected"
    return frozenset(ids)  # type: ignore[arg-type]


@dataclass
class _Context:
    conn: HomeAssistantConnection
    client: HAClient
    writer: HAWriter
    registry: registry_mod.Registry | None
    unit: str | None
    index: dict[str, names.EntityRef]
    deadline: float


def _load(
    *,
    deadline: float | None,
    need_index: bool,
    need_unit: bool,
    reg: registry_mod.Registry | None = None,
) -> _Context:
    """The slow reads, done before the write slot is taken."""
    conn = connection.load_home_assistant()
    stop = deadline if deadline is not None else time.monotonic() + PREPARE_DEADLINE_SEC
    client = HAClient(conn)
    index: dict[str, names.EntityRef] = {}
    if need_index:
        excluded = connection.load_excluded_cameras()
        index = names.for_commands(client.states_index(excluded, deadline=stop), excluded)
    reg = reg or registry_mod.load(conn, deadline=stop)
    unit: str | None = None
    if need_unit:
        try:
            unit = client.temperature_unit(deadline=stop)
        except HouseReadError:
            unit = None  # an unreadable unit refuses ``set_temperature`` rather than guessing
    return _Context(conn, client, HAWriter(conn), reg, unit, index, stop)


def _facts_for(ctx: _Context, entity_ids: tuple[str, ...]) -> dict[str, EntityFacts]:
    """Fresh facts for each entity and, for a group, its members (depth ≤ 2, ≤ 20 each).

    An entity Home Assistant does not know is left out, so the check says ``unknown_entity``.
    Any other read failure propagates.

    NOTE: state, name and device class are read fresh here; the area and device names come
    from the registry cache (5 min, a failed load cached as none for 60 s). While the registry
    is unreadable (refused, slow or a dropped socket) those two are ``None``, so the area rule
    and the device-name words cannot refuse a generically named relay ("Relay 3" in the
    Garage). That is the stated residual of ADR 374; the admin's off-limits list is the remedy.
    """
    facts: dict[str, EntityFacts] = {}

    def read(eid: str) -> None:
        if eid in facts or len(facts) >= MAX_FACT_READS or not _ENTITY_ID.fullmatch(eid):
            return  # past the cap a member stays unread and the check refuses the group
        try:
            detail = ctx.client.entity_detail(eid, deadline=ctx.deadline)
        except HouseReadError as exc:
            if exc.code == "not_found":
                return
            raise
        reg = ctx.registry
        facts[eid] = EntityFacts(
            eid,
            eid.split(".", 1)[0],
            detail.friendly_name or eid.split(".", 1)[1].replace("_", " "),
            detail.device_class,
            detail.members,
            reg.device_name_of(eid) if reg else None,
            reg.area_name_of(eid) if reg else None,
            reg.entity_platform.get(eid) if reg else None,
            detail.state,
            detail.levels,
        )

    frontier = list(entity_ids)
    for _depth in range(off_limits.MAX_GROUP_DEPTH + 1):
        nxt: list[str] = []
        for eid in frontier:
            read(eid)
            f = facts.get(eid)
            if f is not None and f.members:
                nxt.extend(f.members[: off_limits.MAX_GROUP_MEMBERS + 1])
        frontier = [e for e in nxt if e not in facts]
        if not frontier:
            break
    return facts


# -- working a command out -------------------------------------------------------------------


def _needs_unit(action: str) -> bool:
    return action in ("set_temperature", "warmer", "cooler")


def _ask(choices: Sequence[str]) -> Work:
    ids = tuple(i for i in choices if _ENTITY_ID.fullmatch(i))
    offered = ids[:MAX_WHICH_ONE]
    more = " and more" if len(ids) > MAX_WHICH_ONE else ""
    return Work(choices=offered, words="which one: " + ", ".join(offered) + more)


def _nothing(reason: str, **kw) -> Work:
    return Work(refusal=Refusal(reason), **kw)  # type: ignore[arg-type]


def _unpicked(picked: targets.Picked) -> Work | None:
    """A pick that names no devices to read."""
    if picked.status == "which_one":
        return _ask(picked.choices)
    if picked.status == "not_found":
        return _nothing("unknown_entity")
    if picked.status != "ok":
        return _nothing(picked.status)
    return None


def _work_out(
    ctx: _Context,
    picked: targets.Picked,
    action: str,
    value: float | None,
    utterance: str,
    lasting: bool = False,
) -> Work:
    """Fresh facts, groups and count, every device sorted, then one checked call per value.

    Called under the write slot, with an ``ok`` pick.
    """
    facts = _facts_for(ctx, tuple(dict.fromkeys(i for p in picked.parts for i in p.ids)))
    admin_ids = admin_off_limits_ids()

    def check(spec: CallSpec) -> CheckedCall | Refusal:
        return off_limits.check(spec, facts, admin_ids, temperature_unit=ctx.unit)

    def refused(entity_id: str) -> str | None:
        first, smallest = steps.probe(action, value, ctx.unit)
        call = off_limits.call_for(first, [entity_id], smallest)
        result = call if isinstance(call, Refusal) else check(call)
        reason = result.reason if isinstance(result, Refusal) else None
        offline = entity_id in facts and facts[entity_id].state == "unavailable"
        return "offline" if offline and reason != "off_limits" else reason

    settled = targets.settle(picked, facts, ctx.registry, action, refused, lasting=lasting)
    if settled.which_one:
        return _ask(settled.which_one)
    if len(settled.ids) > off_limits.MAX_TARGETS:
        return _nothing("too_many")
    if targets.drops_exception(utterance, settled.ids, facts, ctx.index):
        return _nothing("say_which")

    left_out = [LeftOut(i, reason) for i, reason in settled.left_out]
    fine = []
    for entity_id in settled.ids:
        if reason := refused(entity_id):
            left_out.append(LeftOut(entity_id, reason))
        else:
            fine.append(entity_id)

    calls: dict[tuple, list[str]] = {}
    data: dict[tuple, CallSpec] = {}
    quiet: list[str] = []  # off already or at the limit: said only when it is all of them
    for entity_id, step in steps.values(action, value, fine, facts, ctx.unit).items():
        if isinstance(step, str):
            if step in ("is_off", "at_limit"):
                quiet.append(step)
            else:
                left_out.append(LeftOut(entity_id, step))
            continue
        call = off_limits.call_for(step[0], [entity_id], step[1])
        if isinstance(call, Refusal):
            left_out.append(LeftOut(entity_id, call.reason))
            continue
        key = (call.domain, call.service, tuple(sorted(call.data.items())))
        calls.setdefault(key, []).append(entity_id)
        data[key] = call

    checked = []
    for key, ids in calls.items():
        result = check(CallSpec(key[0], key[1], tuple(ids), data[key].data))
        if isinstance(result, Refusal):
            left_out.extend(LeftOut(i, result.reason) for i in ids)
        else:
            checked.append(result)

    known = {
        i: facts[i].name for i in (*settled.ids, *(x.entity_id for x in left_out)) if i in facts
    }
    seen = {"names": known, "picked": settled.ids}
    if not checked:
        # Nothing to send: the first refusal, with "off already" the last one to choose.
        reasons = [x.reason for x in left_out] + sorted(quiet, key="is_off".__eq__)
        return _nothing(
            reasons[0] if reasons else "unknown_entity", left_out=tuple(left_out), **seen
        )
    if picked.missing:
        left_out.append(LeftOut(None, "unknown_entity"))
    return Work(
        checked=tuple(checked),
        left_out=tuple(left_out),
        words=words_for_calls([c.spec for c in checked]),
        **seen,
    )


def _asks(work: Work | None) -> bool:
    """Whether Lumogis would ask which device is meant."""
    if work is None:
        return False
    return bool(work.choices or (work.refusal and work.refusal.reason == "say_which"))


def _picked(
    ctx: _Context,
    entity: str,
    action: str,
    room: str | None,
    area_hint: str | None,
    recent: targets.Recent | None,
    utterance: str,
) -> tuple[targets.Picked, Work | None, targets.Picked | None]:
    """The pick, what it comes to without reading a device, and where that or what follows may
    ask: the pick for the device the person's sentence names, the normal way by its id. Not
    after a question of this turn."""
    picked = targets.pick(entity, action, room, area_hint, ctx.index, ctx.registry, recent)
    work = _unpicked(picked)
    if (work is not None and not _asks(work)) or (recent and recent.how == "asked"):
        return picked, work, None
    named = targets.named_in_sentence(entity, room, utterance, ctx.index, action)
    if named is None:
        return picked, work, None
    got = targets.pick(named, action, room, area_hint, ctx.index, ctx.registry, recent)
    if got.status != "ok" or [p.ids for p in got.parts] != [(named,)]:
        return picked, work, None
    return picked, work, got


def _answered(
    ctx: _Context,
    work: Work | None,
    picked: targets.Picked,
    named: targets.Picked | None,
    action: str,
    value: float | None,
    utterance: str,
    lasting: bool = False,
) -> Work:
    """:func:`_work_out`, and where that or the pick (*work*) asks, once more with the device
    the sentence names. When that asks too, the first question stands.

    Called under the write slot.
    """
    if work is None:
        work = _work_out(ctx, picked, action, value, utterance, lasting)
    if named and _asks(work):
        again = _work_out(ctx, named, action, value, utterance, lasting)
        if not _asks(again):
            return again
    return work


# -- sending ---------------------------------------------------------------------------------


def _run_calls(writer: HAWriter, checked: Sequence[CheckedCall], deadline: float | None) -> Ran:
    """One post per call. A rejected or unreachable call for several devices is sent again for
    each alone, to know which one failed. A timeout after sending is never repeated."""
    done: list[str] = []
    failed: list[str] = []
    unsure: list[str] = []
    errors: list[HouseWriteError] = []
    outcome: WriteOutcome | None = None
    stopped = False  # the token was refused: nothing more is sent
    queue = list(checked)
    while queue:
        call = queue.pop(0)
        if stopped or (deadline is not None and deadline - time.monotonic() < 1.0):
            failed += call.entity_ids
            errors.append(errors[-1] if stopped else HouseWriteError("timeout"))
            continue
        try:
            outcome = writer.post_service(call, deadline=deadline)
        except HouseWriteError as exc:
            if exc.code == "timeout":
                unsure += call.entity_ids
                errors.insert(0, exc)  # if nothing was done, this is the one to tell
                continue
            alone = (
                len(call.entity_ids) > 1
                and exc.code in ("rejected", "unreachable")
                and (deadline is None or deadline - time.monotonic() >= _RETRY_MIN_SEC)
            )
            if alone:
                queue[:0] = [off_limits.one_of(call, i) for i in call.entity_ids]
                continue
            stopped = exc.code == "auth"
            failed += call.entity_ids
            errors.append(exc)
        else:
            done += call.entity_ids
    error = errors[0] if errors else None
    return Ran(tuple(done), tuple(failed), tuple(unsure), error, outcome)


# -- entry points ----------------------------------------------------------------------------


def prepare(
    entity: str,
    action: str,
    value: float | None = None,
    *,
    room: str | None = None,
    area_hint: str | None = None,
    deadline: float | None = None,
    recent: targets.Recent | None = None,
    utterance: str = "",
    lasting: bool = False,
) -> Prepared:
    """Find the devices, read them fresh and run the check. Never posts.

    ``lasting``: for an automation (see :func:`targets.settle`)."""
    from services import house  # the write slot lives in the package

    ctx = _load(deadline=deadline, need_index=True, need_unit=_needs_unit(action))
    picked, work, named = _picked(ctx, entity, action, room, area_hint, recent, utterance)
    if work is None or named:
        with house.write_slot():
            work = _answered(ctx, work, picked, named, action, value, utterance, lasting)
    if work.refusal is not None:
        return Prepared(None, "", work.refusal, work)
    one = work.checked[0] if len(work.checked) == 1 else None
    return Prepared(one, work.words, None, work)


def _recheck(specs: Sequence[CallSpec], deadline: float | None, *, step: bool) -> Work | Refusal:
    from services import house

    ctx = _load(
        deadline=deadline,
        need_index=False,
        need_unit=any(s.domain == "climate" and s.service == "set_temperature" for s in specs),
    )
    checked: list[CheckedCall] = []
    left_out: list[LeftOut] = []
    with house.write_slot():
        for spec in specs:
            facts = _facts_for(ctx, spec.entity_ids)
            admin_ids = admin_off_limits_ids()
            # The whole stored call first: one off-limits device refuses all.
            result = off_limits.check(spec, facts, admin_ids, temperature_unit=ctx.unit)
            if isinstance(result, Refusal):
                return result
            # A step never switches on: a light or fan that is off by now gets no level.
            level = step and ("brightness_pct" in spec.data or "percentage" in spec.data)
            ids = []
            for i in result.entity_ids:
                if facts[i].state == "unavailable":
                    left_out.append(LeftOut(i, "offline"))
                elif level and facts[i].state == "off":
                    left_out.append(LeftOut(i, "is_off"))
                else:
                    ids.append(i)
            if not ids:
                continue
            if len(ids) < len(result.entity_ids):
                rest = replace(spec, entity_ids=tuple(ids))
                result = off_limits.check(rest, facts, admin_ids, temperature_unit=ctx.unit)
                if isinstance(result, Refusal):
                    return result
            checked.append(result)
    if not checked:
        offline = any(x.reason == "offline" for x in left_out)
        return Refusal("offline" if offline else "is_off")
    return Work(checked=tuple(checked), left_out=tuple(left_out))


def recheck(spec: CallSpec, *, deadline: float | None = None) -> CheckedCall | Refusal:
    """Re-run the check on a stored call, reading every entity and the admin list afresh."""
    result = _recheck([spec], deadline, step=False)
    return result if isinstance(result, Refusal) else result.checked[0]


def recheck_all(
    specs: Sequence[CallSpec], *, step: bool = False, deadline: float | None = None
) -> Work | Refusal:
    """:func:`recheck` for every stored call of one request: one refusal refuses them all.

    What is offline by now is left out. ``step``: the calls came from a relative action, so what
    is off by now is also left out of a call that sets a level. When nothing is left: ``offline``
    if any was offline, else ``is_off``.
    """
    if not specs:
        return Refusal("target_not_allowed")
    return _recheck(specs, deadline, step=step)


def check_lasting(
    specs: Sequence[CallSpec],
    reg: registry_mod.Registry | None,
    *,
    deadline: float | None = None,
) -> tuple[list[CallSpec], frozenset[str]] | Refusal:
    """The calls of an automation on fresh facts: each checked as a whole, then with every group
    replaced by its devices and checked again. Gives the calls and the ids that were groups.

    ``reg`` is the caller's own reading of the rooms and devices, and it must be complete
    (``HouseReadError`` else). A device or group that is offline is refused: an offline group
    says nothing of its members.

    Never posts, and takes no write slot: nothing is switched.
    """
    if reg is None or reg.level != "full":
        raise HouseReadError("bad_response")
    ctx = _load(
        deadline=deadline,
        need_index=False,
        need_unit=any(s.domain == "climate" and s.service == "set_temperature" for s in specs),
        reg=reg,
    )
    admin_ids = admin_off_limits_ids()
    out: list[CallSpec] = []
    groups: set[str] = set()
    for spec in specs:
        facts = _facts_for(ctx, spec.entity_ids)
        result = off_limits.check(spec, facts, admin_ids, temperature_unit=ctx.unit)
        if isinstance(result, Refusal):
            return result
        groups.update(i for i in result.entity_ids if facts[i].members is not None)
        leaves = tuple(
            dict.fromkeys(x for i in result.entity_ids for x in targets.leaves(i, facts))
        )
        rest = off_limits.check(
            replace(spec, entity_ids=leaves), facts, admin_ids, temperature_unit=ctx.unit
        )
        if isinstance(rest, Refusal):
            return rest
        if any(f.state == "unavailable" for f in facts.values()):
            return Refusal("offline")
        out.append(rest.spec)
    return out, frozenset(groups)


def post_service(checked: CheckedCall, *, deadline: float | None = None) -> WriteOutcome:
    """Post an already checked call, under the write slot."""
    from services import house

    if not isinstance(checked, CheckedCall):
        raise TypeError("post_service takes only a CheckedCall")
    conn = connection.load_home_assistant()
    with house.write_slot():
        return HAWriter(conn).post_service(checked, deadline=deadline)


def run_calls(checked: Sequence[CheckedCall], *, deadline: float | None = None) -> Ran:
    """Post already checked calls under one write slot. Raises nothing for a failed post: see
    ``Ran.error``."""
    from services import house

    if not all(isinstance(c, CheckedCall) for c in checked):
        raise TypeError("run_calls takes only CheckedCalls")
    conn = connection.load_home_assistant()
    with house.write_slot():
        return _run_calls(HAWriter(conn), checked, deadline)


def act(
    entity: str,
    action: str,
    value: float | None = None,
    *,
    room: str | None = None,
    area_hint: str | None = None,
    deadline: float | None = None,
    recent: targets.Recent | None = None,
    utterance: str = "",
) -> ActResult:
    """Work out and post one ``house_act`` call. Refusals, "which one" and posts that failed are
    results: whoever asked has to know which devices they were."""
    from services import house

    ctx = _load(deadline=deadline, need_index=True, need_unit=_needs_unit(action))
    picked, work, named = _picked(ctx, entity, action, room, area_hint, recent, utterance)
    ran = Ran()
    if work is None or named:
        with house.write_slot():
            work = _answered(ctx, work, picked, named, action, value, utterance)
            if work.checked:
                ran = _run_calls(ctx.writer, work.checked, ctx.deadline)
    seen = {
        "left_out": work.left_out,
        "names": work.names,
        "picked": work.picked,
        "choices": work.choices,
    }
    if work.refusal is not None:
        return ActResult(False, (), refusal_words(work.refusal), work.refusal, **seen)
    if not work.checked:
        return ActResult(False, (), work.words, **seen)
    calls = tuple(c.spec for c in work.checked)
    return ActResult(
        bool(ran.done),
        ran.done,
        report(calls, ran, work.left_out),
        None,
        ran.outcome,
        ran.done,
        ran.failed,
        ran.unsure,
        calls=calls,
        **seen,
    )
