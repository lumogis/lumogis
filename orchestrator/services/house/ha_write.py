# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The only module that sends anything to Home Assistant (LUM-907).

Every request here is a ``POST /api/services/<domain>/<service>``. A call reaches
:meth:`HAWriter.post_service` only as a :class:`~services.house.off_limits.CheckedCall`, which
only :func:`~services.house.off_limits.check` can build, and ``check`` is fed entity facts read
fresh from Home Assistant at the moment of the call.

Three entry points share one pipeline:

* :func:`prepare` resolves a spoken name and checks the call. It never posts.
* :func:`recheck` re-checks a stored call (an approval, minutes later). It never re-resolves a
  name and never posts.
* :func:`act` is ``prepare`` followed by the post, under one write slot.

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
from dataclasses import dataclass
from dataclasses import field

import httpx
import settings_store
from services.capped_body import BodyDeadline
from services.capped_body import BodyTooLarge
from services.capped_body import read_capped_body
from services.house import connection
from services.house import names
from services.house import off_limits
from services.house import registry as registry_mod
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
PREPARE_DEADLINE_SEC = 12.0
OFF_LIMITS_SETTING = "house.off_limits_entities"
MAX_ADMIN_OFF_LIMITS = 200
MAX_WHICH_ONE = 3
MAX_FACT_READS = 60

_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_PATH_PART = re.compile(r"[a-z0-9_]+")
_LEADING_ARTICLE = re.compile(r"^(?:the|a|an|my)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class WriteOutcome:
    """Home Assistant answered 2xx. ``changed`` is the length of the state list it returned."""

    status: int
    changed: int | None


@dataclass(frozen=True)
class Prepared:
    """Exactly one of: ``checked`` set (``words`` = what would be done); ``refusal`` set; or
    both ``None`` and ``words`` = the "which one" list."""

    checked: CheckedCall | None
    words: str
    refusal: Refusal | None = None


@dataclass(frozen=True)
class ActResult:
    ok: bool
    entity_ids: tuple[str, ...]
    words: str
    refusal: Refusal | None = None
    outcome: WriteOutcome | None = field(default=None, compare=False)


# -- Core vocabulary ------------------------------------------------------------------------

REFUSAL_WORDS: dict[str, str] = {
    "off_limits": "I'm not allowed to operate that.",
    "service_not_allowed": "I can't do that to that device.",
    "target_not_allowed": "I can't do that to that device.",
    "data_not_allowed": "That setting isn't allowed.",
    "too_many": "That's too many devices at once.",
    "unknown_entity": "I couldn't find that device.",
    "group_unreadable": "I couldn't check everything in that group.",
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


def words_for(spec: CallSpec, *, past: bool = False) -> str:
    """Core words for a call: ``turn off light.kitchen`` / ``turned off light.kitchen``."""
    if spec.service == "turn_on" and "brightness_pct" in spec.data:
        verb = ("set the brightness of", "set the brightness of")
    else:
        verb = _VERBS.get(spec.service, ("change", "changed"))
    text = f"{verb[1] if past else verb[0]} {_safe_ids(spec.entity_ids)}"
    for key, value in spec.data.items():
        shown = round(value * 100) if key == "volume_level" else value
        unit = "percent" if key == "volume_level" else _UNITS.get(key)
        text += f" to {shown:g}" + (f" {unit}" if unit else "")
    return text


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
        self, domain: str, service: str, body: dict, *, deadline: float | None = None
    ) -> WriteOutcome:
        if not (_PATH_PART.fullmatch(domain) and _PATH_PART.fullmatch(service)):
            raise HouseWriteError("rejected")
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining < 1.0:
            raise HouseWriteError("timeout")
        read = _WRITE_READ_SEC if remaining is None else max(0.5, min(_WRITE_READ_SEC, remaining))
        try:
            with ha_http_client(self._conn, read_timeout=read, transport=self._transport) as client:
                with client.stream("POST", f"/api/services/{domain}/{service}", json=body) as resp:
                    status = resp.status_code
                    if status in (401, 403):
                        raise HouseWriteError("auth")
                    if status in (400, 404):
                        raise HouseWriteError("rejected")
                    if not 200 <= status < 300:
                        raise HouseWriteError("unreachable")  # a redirect or a 5xx
                    changed: int | None = None
                    try:
                        parsed = json.loads(
                            read_capped_body(resp, max_bytes=MAX_BODY, deadline=deadline)
                        )
                        changed = len(parsed) if isinstance(parsed, list) else None
                    except (BodyTooLarge, BodyDeadline, ValueError, httpx.HTTPError):
                        changed = None  # a 2xx whose body we cannot read still counts as done
                    return WriteOutcome(status, changed)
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


def _load(*, deadline: float | None, need_index: bool, need_unit: bool) -> _Context:
    """The slow reads, done before the write slot is taken."""
    conn = connection.load_home_assistant()
    stop = deadline if deadline is not None else time.monotonic() + PREPARE_DEADLINE_SEC
    client = HAClient(conn)
    index: dict[str, names.EntityRef] = {}
    if need_index:
        index = client.states_index(connection.load_excluded_cameras(), deadline=stop)
    reg = registry_mod.load(conn, deadline=stop)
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


def _check(ctx: _Context, spec: CallSpec) -> CheckedCall | Refusal:
    facts = _facts_for(ctx, spec.entity_ids)
    return off_limits.check(spec, facts, admin_off_limits_ids(), temperature_unit=ctx.unit)


# -- resolution -----------------------------------------------------------------------------


def _which_one(refs: list[names.EntityRef]) -> str:
    ids = [r.entity_id for r in refs if _ENTITY_ID.fullmatch(r.entity_id)][:MAX_WHICH_ONE]
    return "which one: " + ", ".join(ids)


# What people call a kind of device, per domain. A light named "Kitchen" is still "the kitchen
# light" in speech, so a name that matches nothing is tried again without these words.
_KIND_WORDS: dict[str, frozenset[str]] = {
    "light": frozenset({"light", "lights", "lamp", "lamps"}),
    "switch": frozenset({"switch", "plug", "outlet", "socket"}),
    "fan": frozenset({"fan", "fans"}),
    "climate": frozenset({"heating", "heater", "thermostat", "climate", "temperature"}),
    "cover": frozenset(
        {
            "blind",
            "blinds",
            "shutter",
            "shutters",
            "curtain",
            "curtains",
            "shade",
            "shades",
            "cover",
        }
    ),
    "media_player": frozenset({"tv", "television", "speaker", "player", "music", "radio"}),
    "vacuum": frozenset({"vacuum", "hoover", "robot"}),
}


def _match(
    entity: str, pool: dict[str, names.EntityRef], domains: tuple[str, ...]
) -> list[names.EntityRef]:
    """``names.resolve`` on the name, then, when that finds nothing, on the name without the
    words for a kind of device ("the kitchen light" for a light called "Kitchen"). A word is
    dropped only for entities of its own kind, so "study fan" never means the study light. A
    name that is only such words ("the light") means everything of that kind in the pool."""
    refs = names.resolve([entity], pool)[entity]
    if refs:
        return refs
    tokens = names.normalise(entity)
    found: list[names.EntityRef] = []
    for domain in domains:
        kind = _KIND_WORDS.get(domain, frozenset())
        rest = [t for t in tokens if t not in kind]
        if len(rest) == len(tokens):
            continue
        own = {k: r for k, r in pool.items() if r.domain == domain}
        if not rest:
            found += sorted(own.values(), key=lambda r: (r.rank, r.entity_id))
        elif own:
            query = " ".join(rest)
            found += names.resolve([query], own)[query]
    found.sort(key=lambda r: (r.rank, r.entity_id))
    return found[: names.MAX_PER_NAME]


def _resolve(
    ctx: _Context, entity: str, action: str, room: str | None, area_hint: str | None
) -> list[names.EntityRef]:
    """The refs the name means for this action: one, or several when it is ambiguous."""
    domains = off_limits.ACTION_DOMAINS.get(action, ())
    entity = _LEADING_ARTICLE.sub("", (entity or "").strip())  # "the kitchen light" is a name
    # Narrow the index *before* matching: ``names.resolve`` keeps only five hits, and five
    # lights in other rooms must not crowd out the one in the room that was asked for.
    pool = {k: r for k, r in ctx.index.items() if r.domain in domains}
    area = registry_mod.area_for_name(ctx.registry, room) if room else None
    if area is None and not room:
        area = area_hint
    refs: list[names.EntityRef] = []
    if area is not None:
        inside = {k: r for k, r in pool.items() if ctx.registry and ctx.registry.area_of(k) == area}
        refs = _match(entity, inside, domains) if inside else []
    if not refs:  # no room, or a room that leaves nothing: the whole house
        refs = _match(entity, pool, domains)
    q_tokens = names.normalise(entity)
    q_id = (entity or "").strip().lower()
    exact = [r for r in refs if r.entity_id.lower() == q_id or names.normalise(r.name) == q_tokens]
    if exact:  # one exact match is the answer; several exact matches are "which one?"
        return exact
    return refs


def prepare(
    entity: str,
    action: str,
    value: float | None = None,
    *,
    room: str | None = None,
    area_hint: str | None = None,
    deadline: float | None = None,
) -> Prepared:
    """Resolve the name, read the entity fresh and run the check. Never posts."""
    from services import house  # the write slot lives in the package

    ctx = _load(deadline=deadline, need_index=True, need_unit=action == "set_temperature")
    refs = _resolve(ctx, entity, action, room, area_hint)
    if not refs:
        return Prepared(None, "", Refusal("unknown_entity"))
    if len(refs) > 1:
        return Prepared(None, _which_one(refs))
    call = off_limits.call_for(action, [refs[0].entity_id], value)
    if isinstance(call, Refusal):
        return Prepared(None, "", call)
    with house.write_slot():
        checked = _check(ctx, call)
    if isinstance(checked, Refusal):
        return Prepared(None, "", checked)
    return Prepared(checked, words_for(checked.spec))


def recheck(spec: CallSpec, *, deadline: float | None = None) -> CheckedCall | Refusal:
    """Re-run the check on a stored call, reading every entity and the admin list afresh."""
    from services import house

    ctx = _load(
        deadline=deadline,
        need_index=False,
        need_unit=spec.domain == "climate" and spec.service == "set_temperature",
    )
    with house.write_slot():
        return _check(ctx, spec)


def post_service(checked: CheckedCall, *, deadline: float | None = None) -> WriteOutcome:
    """Post an already checked call, under the write slot."""
    from services import house

    if not isinstance(checked, CheckedCall):
        raise TypeError("post_service takes only a CheckedCall")
    conn = connection.load_home_assistant()
    with house.write_slot():
        return HAWriter(conn).post_service(checked, deadline=deadline)


def act(
    entity: str,
    action: str,
    value: float | None = None,
    *,
    room: str | None = None,
    area_hint: str | None = None,
    deadline: float | None = None,
) -> ActResult:
    """Resolve, check and post one ``house_act`` call. Refusals and "which one" are results."""
    from services import house

    ctx = _load(deadline=deadline, need_index=True, need_unit=action == "set_temperature")
    refs = _resolve(ctx, entity, action, room, area_hint)
    if not refs:
        refusal = Refusal("unknown_entity")
        return ActResult(False, (), refusal_words(refusal), refusal)
    if len(refs) > 1:
        return ActResult(False, (), _which_one(refs))
    call = off_limits.call_for(action, [refs[0].entity_id], value)
    if isinstance(call, Refusal):
        return ActResult(False, (), refusal_words(call), call)
    with house.write_slot():
        checked = _check(ctx, call)
        if isinstance(checked, Refusal):
            return ActResult(False, (), refusal_words(checked), checked)
        outcome = ctx.writer.post_service(checked, deadline=ctx.deadline)
    return ActResult(
        True, checked.entity_ids, f"Done: {words_for(checked.spec, past=True)}.", None, outcome
    )
