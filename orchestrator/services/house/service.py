# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The reads behind the two house tools: one call each, bounded in time and size.

Nothing read here is copied anywhere: no table, no cache beyond the in-memory states
index and the Frigate sign-in. Every upstream failure becomes a fixed note; no exception
text, address or token ever leaves this module.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

from services.house import compaction
from services.house import connection
from services.house import names
from services.house import registry as registry_mod
from services.house import state as state_mod
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.frigate_client import EVENT_LIMIT
from services.house.frigate_client import FrigateClient
from services.house.ha_client import MAX_HISTORY_ENTITIES
from services.house.ha_client import HAClient
from services.house.ha_client import StateRead
from services.house.off_limits import is_voice_identity
from services.house.windows import resolve_window

_log = logging.getLogger(__name__)

STATE_DEADLINE_SEC = 10.0
MAX_OPEN_NOW = 12
TIMELINE_DEADLINE_SEC = 15.0
#: The room lists are read within the call's deadline and leave this much for the read itself.
_REGISTRY_HEADROOM_SEC = 3.0
_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

NOTE_INDEX = "I couldn't list Home Assistant's things just now"
NOTE_OPEN_UNREAD = (
    "I couldn't check what else is open, so don't say that everything is closed or locked"
)
NOTE_TOO_LARGE = "too much to read at once; ask about a shorter time or one thing"
NOTE_CAMERAS = "I couldn't read the cameras"
NOTE_OLDEST_CAMERA = "the oldest camera events in this period couldn't be read"
_CAMERA_NOTES = {
    "sign_in_refused": "the Frigate sign-in was refused; an admin should check the password",
    "rate_limited": "Frigate is limiting sign-ins; try again in a few minutes",
}
NOTE_PIN = (
    "the camera connection needs an admin to confirm it again in Settings → Apps → Home Assistant"
)


# --- what a speaker may hear (D-H4) ----------------------------------------------------------

NOTE_PERSONAL = "some things are personal and aren't read out at a speaker"
#: Beside NOTE_PERSONAL when one of them tells of a door: without it "all closed" sounds safe.
NOTE_PERSONAL_DOOR = (
    "at least one door, window or lock is among them, so don't say that everything is closed "
    "or locked"
)

#: Words that mean "the cameras" whatever the cameras are called (speaker view: personal).
_CAMERA_WORDS = frozenset({"camera", "cameras", "frigate"})

#: Domain → the ``device_class`` values that may be read aloud (``None``: any). Everything not
#: listed is personal at a speaker: people, trackers, calendars, to-dos, zones, other domains.
#: Motion and occupancy are left out on purpose: they say which room a person is in.
SPEAKER_READABLE: dict[str, frozenset[str] | None] = {
    **{
        d: None
        for d in (
            "light",
            "switch",
            "fan",
            "climate",
            "cover",
            "lock",
            "alarm_control_panel",
            "vacuum",
            "media_player",
            "weather",
            "sun",
        )
    },
    "binary_sensor": frozenset(
        (
            "door",
            "window",
            "garage_door",
            "opening",
            "lock",
            "smoke",
            "gas",
            "moisture",
            "safety",
            "problem",
            "battery",
        )
    ),
    "sensor": frozenset(
        (
            "temperature",
            "humidity",
            "power",
            "energy",
            "battery",
            "illuminance",
            "pressure",
            "carbon_dioxide",
            "pm25",
            "voltage",
            "current",
            "window",  # a window handle, named so by ``names.build_index``
            "opening",
        )
    ),
}
_PERSONAL_WORDS = frozenset(
    (
        "phone",
        "watch",
        "location",
        "geocoded",
        "room",
        "area",
        "distance",
        "presence",
        "wifi",
        "ble",
    )
)
_ROOM_WORDS = frozenset(("room", "area"))
_NAME_CHECKED_DOMAINS = frozenset(("sensor", "binary_sensor"))
MIN_FIRST_NAME_LETTERS = 3


def member_first_names() -> frozenset[str]:
    """Each active member's first word (≥ 3 letters, folded): ``Zoë`` → ``zoe``.

    A sensor named after a member says where that member is. Fails closed: an unreadable user
    list raises, it never reads as "no members".
    """
    from services import users

    try:
        found: set[str] = set()
        for user in users.list_users():
            if user.disabled:
                continue
            label = users._label(user)  # noqa: SLF001 — the one attribution-label precedence
            tokens = names.normalise(names.fold(label or ""))
            if tokens and len(tokens[0]) >= MIN_FIRST_NAME_LETTERS:
                found.add(tokens[0])
        return frozenset(found)
    except Exception:  # noqa: BLE001
        raise HouseReadError("settings_unavailable") from None


def _area_names(reg: registry_mod.Registry | None) -> tuple[list[str], ...]:
    """The folded words of every room's name, for :func:`speaker_readable`."""
    areas = reg.areas.values() if reg is not None else ()
    return tuple(names.normalise(names.fold(n)) for n in areas)


def _outside_room_names(words: list[str], area_names: tuple[list[str], ...]) -> set[str]:
    """The words that are not part of a room's name."""
    covered = {i for run in area_names for i in names.positions(words, run)}
    return {w for i, w in enumerate(words) if i not in covered}


def speaker_readable(
    ref: names.EntityRef,
    member_first_names: frozenset[str],
    area_names: tuple[list[str], ...] = (),
) -> bool:
    """May this entity be read aloud at a speaker? An allowlist: unknown things are personal.

    "room" and "area" say where a person is, except inside a room's own name ("Living room
    window"). Without the room names every such word counts.
    """
    if ref.domain not in SPEAKER_READABLE:
        return False
    if is_voice_identity(ref.entity_id, None):  # LUM-1111: whose voice is being enrolled
        return False
    classes = SPEAKER_READABLE[ref.domain]
    if classes is not None and ref.device_class not in classes:
        return False
    if ref.domain in _NAME_CHECKED_DOMAINS:
        obj = ref.entity_id.split(".", 1)[1] if "." in ref.entity_id else ref.entity_id
        for text in (ref.name, obj):
            words = names.normalise(names.fold(text))
            if set(words) & ((_PERSONAL_WORDS - _ROOM_WORDS) | member_first_names):
                return False
            if _ROOM_WORDS & _outside_room_names(words, area_names):
                return False
    return True


def _ref_for(entity_id: str, index: dict[str, names.EntityRef]) -> names.EntityRef:
    ref = index.get(entity_id)
    if ref is not None:
        return ref
    obj = entity_id.split(".", 1)[1] if "." in entity_id else entity_id
    return names.EntityRef(entity_id, obj.replace("_", " "), entity_id.split(".", 1)[0], None, 2)


def _cut_note(count: int) -> str:
    return f"{count} more things weren't listed"


def _other_note(count: int) -> str:
    return f"{count} other things of that name, no doors or locks, weren't listed"


def _hidden_note(hidden: list[names.EntityRef]) -> list[str]:
    """Locks and doors that only an excluded camera's name hides (D19) are not lost in silence."""
    if not hidden:
        return []
    return [
        f"{len(hidden)} locks, doors, windows or openers are hidden because their name begins "
        "like an excluded camera's, so don't say that everything is closed or locked"
    ]


@dataclass
class _Asked:
    """What a question about one name reads, and what it leaves out."""

    matches: list[names.EntityRef]
    personal: list[names.EntityRef]  # meant, but not to be read out here
    openers: list[names.EntityRef]  # cut, although it may open a garage or gate ("Garage relay")
    others: int  # cut, and nothing to do with a door
    hidden: list[names.EntityRef]  # behind an excluded camera's name


def _asked_about(
    name: str, index: dict[str, names.EntityRef], readable: Callable[[names.EntityRef], bool]
) -> _Asked:
    """Filtered before the cut, so that things nobody may hear take no place. Only the other
    things of that name are cut to five, never one that tells of a door.
    """
    found = names.for_question(name, index)
    kept = [r for r in found if readable(r)]
    reporting = [r for r in kept if names.tells_of_a_door(r)]
    others = [r for r in kept if not names.tells_of_a_door(r)]
    others.sort(key=names.is_opener_switch)  # stable
    room = max(names.MAX_PER_NAME - len(reporting), 1)  # one: "garage" may be a light's name
    openers = [r for r in others[room:] if names.may_open_a_garage(r)]
    hidden = {r.entity_id: r for r in getattr(index, "hidden", ())}
    return _Asked(
        reporting + others[:room],
        [r for r in found if r not in kept],
        openers,
        len(others[room:]) - len(openers),
        names.for_question(name, hidden),
    )


def _choose(
    refs: list[names.EntityRef], states: dict[str, StateRead]
) -> tuple[list[names.EntityRef], int]:
    """The lines of a question about the whole house, and how many things have none.

    What is open or unlocked comes first, then what Home Assistant can't tell, then the locks.
    A camera's switches and sensors and the blinds tell of no door: last. Every lock has its
    line, also in a house with more open windows than lines, but a few lines stay for what is
    open in a house with very many locks.
    """

    def urgent(ref: names.EntityRef) -> bool:
        state = states[ref.entity_id].state
        return (names.is_open(ref, state) or names.is_uncertain(state)) and (
            names.tells_of_a_door(ref) and not names.is_shade(ref)
        )

    def order(ref: names.EntityRef) -> tuple[bool, ...]:
        state = states[ref.entity_id].state
        door = names.tells_of_a_door(ref) and not names.is_shade(ref)
        active = door and names.is_open(ref, state)
        uncertain = door and names.is_uncertain(state)
        return (not door, not active, not uncertain, not names.is_lock(ref))

    refs = sorted(refs, key=order)
    others = [r for r in refs if not names.is_lock(r)]
    kept_free = min(sum(map(urgent, others)), names.MAX_PER_NAME)
    locks = [r for r in refs if names.is_lock(r)][: names.MAX_SUMMARY_LINES - kept_free]
    listed = {*locks, *others[: names.MAX_SUMMARY_LINES - len(locks)]}
    return [r for r in refs if r in listed], len(refs) - len(listed)


def _personal_notes(personal: list[names.EntityRef]) -> list[str]:
    if any(names.tells_of_a_door(r) for r in personal):
        return [NOTE_PERSONAL, NOTE_PERSONAL_DOOR]
    return [NOTE_PERSONAL] if personal else []


def _doors_meant(
    asked: list[str], index: names.Index, readable: Callable[[names.EntityRef], bool]
) -> bool:
    """May the question be if the house is locked up? The model chooses the names ("security",
    "front entrance"), so a name nothing has counts as well as one that means a door."""
    return bool(asked) and any(
        names.asks_of_an_opening(name)
        or not (got := _asked_about(name, index, readable)).matches
        or any(names.tells_of_a_door(r) for r in got.matches)
        for name in asked
    )


def _open_now(
    index: names.Index,
    states: dict[str, StateRead],
    readable: Callable[[names.EntityRef], bool],
) -> tuple[list[names.EntityRef], int, list[names.EntityRef]]:
    """Every door, window and lock that is open, unlocked or not known; how many more; and what
    tells of a door but may not be read out here, open or not: the note must not tell which."""
    doors = [
        r
        for r in names.security_set(index)
        if r.entity_id in states and names.tells_of_a_door(r) and not names.is_shade(r)
    ]
    active = [r for r in doors if names.is_open(r, states[r.entity_id].state)]
    unknown = [r for r in doors if names.is_uncertain(states[r.entity_id].state)]
    found = [r for r in active + unknown if readable(r) and not names.is_opener_switch(r)]
    # A lock is never the one that is cut, also when it is only offline.
    found.sort(key=lambda r: not names.is_lock(r))
    return found[:MAX_OPEN_NOW], len(found[MAX_OPEN_NOW:]), [r for r in doors if not readable(r)]


def _windows_note(
    index: names.Index,
    states: dict[str, StateRead],
    readable: Callable[[names.EntityRef], bool],
) -> list[str]:
    """Said by Core when it is certain, because ``open_now`` names doors too and a small model
    took an open door for a window ("most of the windows are closed, but the back door ...")."""
    may_be = [r for r in index.values() if names.is_window(r) or names.may_be_a_window(r)]
    sure = (
        any(names.is_window(r) for r in may_be)
        and not index.hidden
        and all(
            r.entity_id in states
            and readable(r)
            and not names.is_open(r, states[r.entity_id].state)
            and not names.is_uncertain(states[r.entity_id].state)
            for r in may_be
        )
        and not any(
            names.may_be_an_unread_window(r, states[r.entity_id].state)
            for r in index.values()
            if r.entity_id in states
        )
    )
    if sure:
        return ["All windows that Home Assistant knows are closed; an open door is not a window"]
    open_door = any(
        readable(r) and names.is_open_door(r, states[r.entity_id].state)
        for r in index.values()
        if r.entity_id in states
    )
    return ["An open door is not a window"] if open_door else []


def _whole_house(
    asked: list[str],
    index: names.Index,
    states: dict[str, StateRead],
    readable: Callable[[names.EntityRef], bool],
    result: state_mod.StateResult,
    line: Callable[[names.EntityRef, StateRead], state_mod.StateLine],
) -> None:
    """The summary, or a question about all doors, windows or locks, from one instant.

    ``_open_now`` adds whatever is open and wasn't asked for.
    """
    house = [r for r in names.security_set(index) if r.entity_id in states]
    hidden = list(index.hidden)
    wanted: list[names.EntityRef] = []
    personal: list[names.EntityRef] = []
    others = 0
    personal_names = 0
    if not asked:
        wanted, personal = house, [r for r in house if names.tells_of_a_door(r)]
    for name in asked:
        got = _asked_about(name, index, readable)
        wanted += got.matches + got.openers
        personal += got.personal
        others += got.others
        if got.personal and not got.matches:
            personal_names += 1
        elif not got.matches:
            result.not_found.append(name)
    refs = [r for r in dict.fromkeys(wanted) if readable(r) and r.entity_id in states]
    lines, left_out = _choose(refs, states)
    result.lines += [line(r, states[r.entity_id]) for r in lines]
    unread = [r for r in personal if not readable(r)]
    result.notes += [n for n in _personal_notes(unread) if n not in result.notes]
    result.notes += _hidden_note(hidden)
    if left_out:
        result.notes.append(_cut_note(left_out))
    if others:
        result.notes.append(_other_note(others))
    if names.asks_for_windows(asked):
        result.notes += _windows_note(index, states, readable)
    result.personal_only = personal_names > 0 and not lines and not result.not_found


def _speaker_filter_rows(
    logbook: list,
    history: list,
    index: dict[str, names.EntityRef],
    first_names: frozenset[str],
    area_names: tuple[list[str], ...],
) -> tuple[list, list]:
    """Keep only rows about things a speaker may read; a row naming no entity is dropped."""

    def ok(eid: object) -> bool:
        return isinstance(eid, str) and speaker_readable(
            _ref_for(eid, index), first_names, area_names
        )

    def told(eid: str, row: object) -> bool:
        state = row.get("state") if isinstance(row, dict) else None
        return not names.is_free_text(_ref_for(eid, index), state)

    log = [
        r for r in logbook if isinstance(r, dict) and ok(eid := r.get("entity_id")) and told(eid, r)
    ]
    hist = []
    for series in history:
        if not (isinstance(series, list) and series and isinstance(series[0], dict)):
            continue
        eid = series[0].get("entity_id")
        if ok(eid) and (kept := [row for row in series if told(eid, row)]):
            hist.append([{**kept[0], "entity_id": eid}, *kept[1:]])  # only the first row names it
    return log, hist


def _zone(client: HAClient, deadline: float) -> tuple[ZoneInfo, str]:
    try:
        name = client.config(deadline=deadline).get("time_zone")
        if isinstance(name, str) and name:
            return ZoneInfo(name), name
    except ZoneInfoNotFoundError:
        pass
    return ZoneInfo("UTC"), "UTC"


# --- house_state -----------------------------------------------------------------------


def read_state(
    things: list[str] | None = None, *, now: datetime | None = None, speaker_view: bool = False
) -> state_mod.StateResult:
    """Current state of the named things, or the security summary when none are named.

    ``speaker_view`` keeps only what ``speaker_readable`` accepts (D-H4); Web chat passes none.
    """
    first_names = member_first_names() if speaker_view else frozenset()
    conn = connection.load_home_assistant()
    excluded = connection.load_excluded_cameras()
    deadline = time.monotonic() + STATE_DEADLINE_SEC
    now = now or datetime.now(timezone.utc)
    client = HAClient(conn)
    tz, tz_name = _zone(client, deadline)
    reg = None
    if speaker_view:
        reg = registry_mod.load(conn, deadline=deadline - _REGISTRY_HEADROOM_SEC)
    area_names = _area_names(reg)
    result = state_mod.StateResult(time_zone=tz_name)
    asked = [t for t in (things or []) if isinstance(t, str) and t.strip()][:5]

    def readable(ref: names.EntityRef) -> bool:
        return not speaker_view or speaker_readable(ref, first_names, area_names)

    index: names.Index | None = None
    hidden: list[names.EntityRef] = []
    try:
        # One fresh read of every state, one instant.
        index, states = client.states_snapshot(excluded, deadline=deadline)
        if _doors_meant(asked, index, readable):
            now_open, more, personal = _open_now(index, states, readable)
            result.open_now = [
                state_mod.state_line(r, states[r.entity_id], tz, now, index.started)
                for r in now_open
            ]
            if more:
                result.notes.append(f"{more} more things are open or offline")
            whole = (
                bool(now_open)
                or len(asked) > 1
                or names.asks_for_all(asked)
                or not _asked_about(asked[0], index, readable).matches
            )
            if whole:  # "front door, alarm": is the house locked up?
                result.notes += _personal_notes(personal)
                hidden = list(index.hidden)
        if not asked or names.asks_for_all(asked):
            _whole_house(
                asked,
                index,
                states,
                readable,
                result,
                lambda ref, read: state_mod.state_line(ref, read, tz, now, index.started),
            )
            return result
    except HouseReadError as exc:
        if exc.code == "auth" or not asked:
            raise
        index = client.cached_index(excluded)  # the things asked about may still be readable
        result.notes.append(NOTE_INDEX if index is None else NOTE_OPEN_UNREAD)
    seen: set[str] = set()
    failed: HouseReadError | None = None
    personal_names = 0
    cut: set[str] = set()
    others = 0
    for name in asked:
        if index is not None:
            got = _asked_about(name, index, readable)
            matches, personal = got.matches, got.personal
            cut.update(r.entity_id for r in got.openers)
            others += got.others
            hidden += got.hidden
        elif _ENTITY_ID.match(name.strip().lower()) and not names.excluded_by_camera(
            name.strip().lower(), excluded
        ):
            eid = name.strip().lower()
            ref = names.EntityRef(eid, eid, eid.split(".", 1)[0], None, 2)
            matches, personal = ([ref], []) if readable(ref) else ([], [ref])
        else:
            result.not_read.append(name)
            continue
        if personal:
            result.notes += [n for n in _personal_notes(personal) if n not in result.notes]
            if not matches:
                personal_names += 1
                continue  # personal, not "missing": the note says why there is no line
        if not matches:
            result.not_found.append(name)
            continue
        for ref in matches:
            if ref.entity_id in seen:
                continue
            if len(result.lines) >= names.MAX_SUMMARY_LINES:
                cut.add(ref.entity_id)
                continue
            if deadline - time.monotonic() < 1.0:
                if name not in result.not_read:
                    result.not_read.append(name)
                break
            try:
                read = client.state(ref.entity_id, deadline=deadline)
            except HouseReadError as exc:
                if exc.code == "not_found":
                    client.drop_index()
                    if name not in result.not_found:
                        result.not_found.append(name)
                    continue
                if exc.code in ("deadline", "too_large"):
                    if name not in result.not_read:
                        result.not_read.append(name)
                    break
                if exc.code == "auth":
                    raise
                failed = exc  # one bad read must not discard what the others answered
                if name not in result.not_read:
                    result.not_read.append(name)
                continue
            seen.add(ref.entity_id)
            if (
                index is None and read.name
            ):  # read by id with no index: the name comes from the read
                ref = names.EntityRef(ref.entity_id, read.name, ref.domain, None, ref.rank)
            result.lines.append(
                state_mod.state_line(ref, read, tz, now, getattr(index, "started", None))
            )
    if cut := cut - seen:
        result.notes.append(_cut_note(len(cut)))
    if others:
        result.notes.append(_other_note(others))
    result.notes += _hidden_note(list(dict.fromkeys(hidden)))
    if failed is not None and not result.lines:
        raise failed
    if index is None and not result.lines and not result.not_found:
        raise HouseReadError("unreachable")
    # "Everything asked about was personal": a name that was not found is not personal.
    result.personal_only = (
        speaker_view
        and personal_names > 0
        and not result.lines
        and not result.not_read
        and not result.not_found
    )
    return result


# --- house_timeline --------------------------------------------------------------------


def _camera_for_about(
    about: str, frigate: FrigateClient, excluded: tuple[str, ...], deadline: float
) -> list[str]:
    """Cameras whose name holds every word of *about* (excluded cameras are never named)."""
    try:
        cams, _src = frigate.known_cameras(deadline=deadline)
    except HouseReadError:
        return []
    barred = {c.lower() for c in excluded}
    q = set(names.normalise(about))
    return [c for c in cams if c.lower() not in barred and q and q <= set(names.normalise(c))]


def _row_is_hidden(ref: names.EntityRef, excluded: tuple[str, ...]) -> bool:
    """The log hides by the thing's name too, not only by its id (``names.row_hidden``)."""
    return names.tells_of_a_door(ref) and names.row_hidden(
        {"entity_id": ref.entity_id, "name": ref.name}, excluded
    )


def _hidden_from_the_log(
    index: dict[str, names.EntityRef], excluded: tuple[str, ...]
) -> list[names.EntityRef]:
    by_id = list(getattr(index, "hidden", ()))
    return by_id + [r for r in index.values() if _row_is_hidden(r, excluded)]


def read_timeline(
    window: str | None = None,
    about: str | None = None,
    start: str | None = None,
    end: str | None = None,
    *,
    now: datetime | None = None,
    speaker_view: bool = False,
) -> compaction.TimelineResult:
    """What happened in a period, compacted. ``windows.BadWindow`` on unusable arguments.

    ``speaker_view`` keeps only rows about things ``speaker_readable`` accepts and reads no
    camera at all: a person, car or animal at a camera is presence (D-H4).
    """
    first_names = member_first_names() if speaker_view else frozenset()
    conn = connection.load_home_assistant()
    excluded = connection.load_excluded_cameras()
    deadline = time.monotonic() + TIMELINE_DEADLINE_SEC
    now = now or datetime.now(timezone.utc)
    ha = HAClient(conn)
    tz, tz_name = _zone(ha, deadline)
    reg = None
    if speaker_view:
        reg = registry_mod.load(conn, deadline=deadline - _REGISTRY_HEADROOM_SEC)
    area_names = _area_names(reg)
    win = resolve_window(window, start, end, tz=tz_name, now=now)

    notes: list[str] = []
    frigate_conn = None
    frigate_state = "not_connected"
    try:
        frigate_conn = connection.load_frigate()
        if frigate_conn is None:
            frigate_state = "off" if _frigate_configured_but_off() else "not_connected"
        else:
            frigate_state = "connected"
    except HouseReadError:
        frigate_state = "unreachable"
        notes.append(NOTE_CAMERAS)
    frigate = FrigateClient(frigate_conn) if frigate_conn and not speaker_view else None

    try:
        index = ha.states_index(excluded, deadline=deadline)
    except HouseReadError as exc:
        if exc.code == "auth":
            raise
        index = {}
        notes.append(NOTE_INDEX)

    found_any = False
    entity_ids: list[str] = []
    labels: list[str] = []
    cameras: list[str] = []
    about = (about or "").strip()
    hidden = [] if about else _hidden_from_the_log(index, excluded)
    if about:
        if index:
            got = _asked_about(
                about,
                index,
                lambda r: not speaker_view or speaker_readable(r, first_names, area_names),
            )
            entity_ids = [r.entity_id for r in got.matches]
            found_any = bool(got.matches or got.personal)
            if got.openers:
                notes.append(_cut_note(len(got.openers)))
            if got.others:
                notes.append(_other_note(got.others))
            hidden = got.hidden + [r for r in got.matches if _row_is_hidden(r, excluded)]
        # NOTE: "driveway person" keeps only the label; a camera named alongside a label is not
        # looked for, so person events from every camera come back.
        labels = [t for t in names.normalise(about) if t in names.FRIGATE_LABELS]
        if frigate is not None and not entity_ids and not labels:
            cameras = _camera_for_about(about, frigate, excluded, deadline)
        elif frigate is not None and entity_ids:
            cameras = _camera_for_about(about, frigate, excluded, deadline)
        camera_word = speaker_view and bool(set(names.normalise(names.fold(about))) & _CAMERA_WORDS)
        if speaker_view and not entity_ids and (found_any or labels or camera_word):
            personal = compaction.compact(
                [], window=win, cameras="not_asked", notes=[*notes, NOTE_PERSONAL]
            )
            personal.personal_only = True
            return personal
        notes += _hidden_note(hidden)
        if not entity_ids and not labels and not cameras:
            return compaction.compact(
                [],
                window=win,
                cameras="not_asked",
                notes=notes,
                not_found=[about],
            )

    else:
        notes += _hidden_note(hidden)

    entity_only = bool(entity_ids) and not labels and not cameras
    logbook: list = []
    history: list = []
    events: list = []
    at_least = False

    try:
        logbook = ha.logbook(win.start_utc, win.end_utc, entity_ids or None, deadline=deadline)
    except HouseReadError as exc:
        if exc.code == "auth":
            raise
        # NOTE: any other failure of the log (no logbook integration, a 5xx) leaves history and
        # cameras readable, so it is a note, not a failed answer.
        notes.append(
            NOTE_TOO_LARGE
            if exc.code == "too_large"
            else "the log read ran out of time"
            if exc.code == "deadline"
            else "I couldn't read Home Assistant's log just now"
        )
    if entity_ids:
        try:
            history = ha.history(win.start_utc, win.end_utc, entity_ids, deadline=deadline)
        except HouseReadError as exc:
            if exc.code == "auth":
                raise
            notes.append("the history of that thing couldn't be read")
        if (left := len(entity_ids) - MAX_HISTORY_ENTITIES) > 0:
            notes.append(f"the history of {left} of these things wasn't read")

    if speaker_view:
        logbook, history = _speaker_filter_rows(logbook, history, index, first_names, area_names)
        notes.append(NOTE_PERSONAL)
    cameras_state = "not_asked" if speaker_view else frigate_state
    if frigate is not None and entity_only:
        cameras_state = "not_asked"
    elif frigate is not None:
        try:
            # NOTE: excluded cameras are filtered after the read, so one with 200+ events can
            # crowd the page; Frigate has no "not these cameras" filter.
            first = frigate.events(
                win.start_utc.timestamp(),
                win.end_utc.timestamp(),
                cameras or None,
                labels or None,
                EVENT_LIMIT,
                deadline=deadline,
            )
            events = list(first)
            if len(first) >= EVENT_LIMIT:
                at_least = True
                if not labels:  # the oldest events are the ones a newest-first page cut
                    try:
                        more = frigate.events(
                            win.start_utc.timestamp(),
                            win.end_utc.timestamp(),
                            cameras or None,
                            ["person"],
                            EVENT_LIMIT,
                            deadline=deadline,
                        )
                        have = {e.get("id") for e in events}
                        events += [e for e in more if e.get("id") not in have]
                    except HouseReadError:
                        notes.append(NOTE_OLDEST_CAMERA)
        except HouseReadError as exc:
            cameras_state = "unreachable"
            if exc.code == "tls" and frigate_conn is not None and frigate_conn.tls_cert_pem:
                notes.append(NOTE_PIN)
            else:
                notes.append(_CAMERA_NOTES.get(exc.code, NOTE_CAMERAS))
    items = compaction.build_items(
        logbook=logbook,
        history=history,
        events=events,
        index=index,
        window=win,
        excluded=excluded,
        timers=bool(entity_ids) and all(e.startswith("automation.") for e in entity_ids),
    )
    return compaction.compact(
        items,
        window=win,
        cameras=cameras_state,  # type: ignore[arg-type]
        notes=notes,
        at_least_events=at_least,
    )


def _frigate_configured_but_off() -> bool:
    from services import credential_tiers

    try:
        return credential_tiers.household_get_record(connection.FRIGATE) is not None
    except Exception:  # noqa: BLE001
        return False


__all__ = ["read_state", "read_timeline", "HouseNotConnected", "HouseReadError"]
