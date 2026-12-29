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
from datetime import datetime
from datetime import timezone
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

from services.house import compaction
from services.house import connection
from services.house import names
from services.house import registry as registry_mod
from services.house import rooms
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
_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

MAX_ROOM_LOG_ENTITIES = 40
#: The room lists are read within the call's deadline and leave this much for the read itself.
_REGISTRY_HEADROOM_SEC = 3.0
NOTE_SPEAKER_ROOM = "this is only about the room the speaker is in"
NOTE_NO_ROOM = "Home Assistant has no room with that name"
NOTE_WHICH_ROOM = "I can't tell which room this is asked in; the question needs the room's name"
NOTE_ROOMS = "I couldn't read which rooms things are in, so this went by their names only"
NOTE_ROOMS_PARTLY = (
    "I could only read part of the room list, so something in this room may be missing"
)
NOTE_NO_CAMERA = "there is no camera I can read in that room"
NOTE_FLOOR = "I can't tell which rooms are on which floor, so this may leave some out"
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


def _windows_note(
    index: names.Index,
    states: dict[str, StateRead],
    readable: Callable[[names.EntityRef], bool],
) -> list[str]:
    """Said by Core when it is certain, because ``open_now`` names doors too and a small model
    took an open door for a window ("most of the windows are closed, but the back door ...")."""
    may_be = [r for r in index.values() if rooms.is_window(r) or names.may_be_a_window(r)]
    sure = (
        any(r.device_class == "window" or names.has_window_word(r) for r in may_be)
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


def _zone(client: HAClient, deadline: float) -> tuple[ZoneInfo, str, str | None]:
    """The house's time zone (and its name) and temperature unit."""
    config = client.config(deadline=deadline)
    unit = config.get("temperature_unit")
    try:
        name = config.get("time_zone")
        if isinstance(name, str) and name:
            return ZoneInfo(name), name, unit
    except ZoneInfoNotFoundError:
        pass
    return ZoneInfo("UTC"), "UTC", unit


# --- house_state -----------------------------------------------------------------------


def _room_notes(found: rooms.Found, room: str, reg: registry_mod.Registry | None) -> list[str]:
    """What to say about how the room was understood."""
    notes = []
    if found.status == "no_such_room":
        notes.append(NOTE_NO_ROOM)
    if found.status == "which_room_are_you_in":
        notes.append(NOTE_WHICH_ROOM)
    if room and reg is None:
        notes.append(NOTE_ROOMS)
    if reg is not None and reg.level == "entities_only" and (room or found.areas):
        notes.append(NOTE_ROOMS_PARTLY)
    if found.from_hint:
        notes.append(NOTE_SPEAKER_ROOM)
    if found.floor:
        notes.append(NOTE_FLOOR)
    return notes


def _unplaced_ids(
    found: rooms.Found,
    speaker_view: bool,
    first_names: frozenset[str],
    area_names: tuple[list[str], ...],
) -> set[str]:
    """The windows, doors and locks no room could list; at a speaker only those it may hear."""
    return {
        r.entity_id
        for r in found.unplaced
        if not speaker_view or speaker_readable(r, first_names, area_names)
    }


def _unplaced_note(count: int) -> str:
    one = count == 1
    what = "window, door or lock has" if one else "windows, doors or locks have"
    return (
        f"{count} {what} no room in Home Assistant and {'is' if one else 'are'}n't in this answer"
    )


def _cut_note(count: int) -> str:
    return f"{count} more things weren't listed"


def _other_note(count: int) -> str:
    return f"{count} other things of that name, no doors or locks, weren't listed"


def _hidden_note(hidden: list[names.EntityRef]) -> list[str]:
    """Locks and doors excluded by their own name (D19) are not lost in silence."""
    if not hidden:
        return []
    return [
        f"{len(hidden)} doors, windows or locks are hidden because of an excluded camera or "
        "name in Settings, so don't say that everything is closed or locked"
    ]


def _is_door(ref: names.EntityRef) -> bool:
    """Does it tell whether a door, window or lock is open? A blind doesn't, nor does a plug that
    only carries the word."""
    if names.is_shade(ref):
        return False
    return names.tells_of_a_door(ref) or (rooms.is_opening(ref) and not names.is_opener_switch(ref))


def _may_be_open(ref: names.EntityRef, read: StateRead) -> bool:
    """Open, unlocked, moving, or not known to Home Assistant."""
    return _is_door(ref) and (names.is_open(ref, read.state) or names.is_uncertain(read.state))


def _house_doors(index: dict[str, names.EntityRef]) -> list[names.EntityRef]:
    """What the summary lists: the security set, and doors only another language's name tells."""
    named = [r for r in index.values() if _is_door(r)]
    return list(dict.fromkeys([*names.security_set(index), *named]))


def _personal_notes(personal: list[names.EntityRef]) -> list[str]:
    if any(_is_door(r) for r in personal):
        return [NOTE_PERSONAL, NOTE_PERSONAL_DOOR]
    return [NOTE_PERSONAL] if personal else []


def _of_that_name(
    refs: list[names.EntityRef],
) -> tuple[list[names.EntityRef], list[str]]:
    """The things called by a name, and the notes about those cut.

    A camera called "Front Door" brings a dozen of them. What tells of a door is never cut, locks
    first; of the others five stay, and one at least: "garage" may be a light's name.
    """
    doors = sorted(
        (r for r in refs if names.tells_of_a_door(r)), key=lambda r: names.locks_first(r)[0]
    )
    others = [r for r in refs if not names.tells_of_a_door(r)]
    others.sort(key=names.is_opener_switch)  # stable
    room = max(names.MAX_PER_NAME - len(doors), 1)
    openers = sum(map(names.may_open_a_garage, others[room:]))
    rest = len(others[room:]) - openers
    notes = [_cut_note(openers)] if openers else []
    return doors + others[:room], notes + ([_other_note(rest)] if rest else [])


def _choose(
    refs: dict[names.EntityRef, bool], states: dict[str, StateRead], *, doors_first: bool
) -> tuple[list[names.EntityRef], int]:
    """The lines of a wide question, and how many things have none.

    What was named exactly (``True``) comes first, then doors, windows and locks that are open or
    not known, then the locks. Every lock has its line, also in a house with more open windows
    than lines, but a few lines stay for what is open in a house with very many locks.
    """

    def order(ref: names.EntityRef) -> tuple:
        read = states[ref.entity_id]
        door = _is_door(ref)
        return (
            not refs[ref],
            not (door and names.is_open(ref, read.state)),
            not _may_be_open(ref, read),
            not names.is_lock(ref),
            doors_first and not door,
            not names.is_open(ref, read.state),
            ref.rank,
            ref.entity_id,
        )

    ordered = sorted(refs, key=order)
    others = [r for r in ordered if not names.is_lock(r)]
    urgent = sum(refs[r] or _may_be_open(r, states[r.entity_id]) for r in others)
    kept_free = min(urgent, names.MAX_PER_NAME)
    locks = [r for r in ordered if names.is_lock(r)][: names.MAX_SUMMARY_LINES - kept_free]
    listed = {*locks, *others[: names.MAX_SUMMARY_LINES - len(locks)]}
    return [r for r in ordered if r in listed], len(ordered) - len(listed)


def _doors_meant(name: str, found: rooms.Found) -> bool:
    """May the question be if the house is locked up? The model chooses the names ("security",
    "front entrance"), so a name nothing has counts as well as one that means a door. "Living
    room" is about that room, although it has a window."""
    in_a_room = bool(found.areas) and not found.loose
    return rooms.asks_of_an_opening(name) or (
        not in_a_room and (not found.refs or any(map(_is_door, found.refs)))
    )


def _open_now(
    index: names.Index,
    states: dict[str, StateRead],
    readable: Callable[[names.EntityRef], bool],
) -> tuple[list[names.EntityRef], int, list[names.EntityRef]]:
    """Every door, window and lock that is open, unlocked or not known; how many more; and what
    tells of a door but may not be read out here, open or not: the note must not tell which."""
    doors = [r for r in _house_doors(index) if r.entity_id in states and _is_door(r)]
    found = [
        r
        for r in doors
        if readable(r) and not names.is_opener_switch(r) and _may_be_open(r, states[r.entity_id])
    ]
    # A lock is never the one that is cut, also when it is only offline.
    found.sort(
        key=lambda r: (not names.is_lock(r), not names.is_open(r, states[r.entity_id].state))
    )
    return found[:MAX_OPEN_NOW], len(found[MAX_OPEN_NOW:]), [r for r in doors if not readable(r)]


def _hidden_by(
    thing: str,
    room: str,
    hint: str | None,
    index: dict[str, names.EntityRef],
    reg: registry_mod.Registry | None,
) -> list[names.EntityRef]:
    """The locks and doors this question means that were excluded by their own name."""
    hidden = {r.entity_id: r for r in getattr(index, "hidden", ())}
    return list(rooms.find(thing, room, hint, hidden, reg).refs) if hidden else []


def _asked_words(thing: str, room: str) -> str:
    """The caller's own words for what was asked about, for ``not_found``."""
    return f"{thing} in {room}" if thing and room else thing or room


def read_state(
    things: list[str] | None = None,
    *,
    room: str | None = None,
    room_hint: str | None = None,
    now: datetime | None = None,
    speaker_view: bool = False,
) -> state_mod.StateResult:
    """Current state of the named things, or the security summary when nothing is named.

    A thing may be a name or a kind ("window"), and ``room`` narrows it. ``room_hint`` is the
    area of the speaker the question was asked at. ``speaker_view`` keeps only what
    ``speaker_readable`` accepts (D-H4); Web chat passes none.
    """
    first_names = member_first_names() if speaker_view else frozenset()
    conn = connection.load_home_assistant()
    excluded = connection.load_excluded_cameras()
    deadline = time.monotonic() + STATE_DEADLINE_SEC
    now = now or datetime.now(timezone.utc)
    client = HAClient(conn)
    tz, tz_name, unit = _zone(client, deadline)
    result = state_mod.StateResult(time_zone=tz_name)
    asked = [t for t in (things or []) if isinstance(t, str) and t.strip()][:5]
    said = len(asked)
    room = (room or "").strip()
    reg = None
    if asked or room or speaker_view:
        reg = registry_mod.load(conn, deadline=deadline - _REGISTRY_HEADROOM_SEC)
    area_names = _area_names(reg)
    _, room, room_hint = rooms.unscoped("", room, room_hint, {}, reg)

    def readable(ref: names.EntityRef) -> bool:
        return not speaker_view or speaker_readable(ref, first_names, area_names)

    states = None
    index = None
    if asked or room:
        try:  # one fresh read of every state, one instant
            index, states = client.states_snapshot(excluded, deadline=deadline)
        except HouseReadError as exc:
            if exc.code == "auth":
                raise
            index = client.cached_index(excluded)  # the things asked about may still be readable
            result.notes.append(NOTE_INDEX if index is None else NOTE_OPEN_UNREAD)
        if index is not None and not room:  # "everything" names nothing
            asked = [t for t in asked if rooms.unscoped(t, "", None, index, reg)[0]]

    if not asked and not room:  # the summary: one fresh read of every state, one instant
        if states is None:
            index, states = client.states_snapshot(excluded, deadline=deadline)
        house = [r for r in _house_doors(index) if r.entity_id in states]
        summary, left = _choose({r: False for r in house if readable(r)}, states, doors_first=True)
        for ref in summary:
            read = states[ref.entity_id]
            result.lines.append(
                state_mod.state_line(
                    ref, read, tz, now, temperature_unit=unit, started=index.started
                )
            )
        result.notes += _personal_notes([r for r in house if not readable(r) and _is_door(r)])
        result.notes += _hidden_note(list(index.hidden))
        if left:
            result.notes.append(_cut_note(left))
        return result

    picked: list[tuple[str, str, list[names.EntityRef]]] = []  # (words asked, thing, devices)
    wide = False
    all_windows = False
    doors_meant = len(asked) < said  # "front door, everything"
    personal_names = 0
    hidden: list[names.EntityRef] = []
    cuts: list[str] = []
    unplaced: set[str] = set()  # windows, doors and locks no room could list
    listed: set[str] = set()
    for name in asked or [""]:
        label = _asked_words(name, room)
        overview = False
        if index is not None:
            found = rooms.find(name, room, room_hint, index, reg)
            matches = list(found.refs)
            wide = wide or found.wide
            all_windows = all_windows or (not found.areas and rooms.asks_for_windows(name))
            doors_meant = doors_meant or _doors_meant(name, found)
            hidden += _hidden_by(name, room, room_hint, index, reg)
            overview = found.overview
            unplaced |= _unplaced_ids(found, speaker_view, first_names, area_names)
            result.notes += [n for n in _room_notes(found, room, reg) if n not in result.notes]
            if found.status == "no_such_room":
                label = room
        elif _ENTITY_ID.match(name.strip().lower()) and not names.excluded_by_camera(
            name.strip().lower(), excluded
        ):
            eid = name.strip().lower()
            matches = [names.EntityRef(eid, eid, eid.split(".", 1)[0], None, 2)]
        else:
            if name:
                result.not_read.append(name)
            continue
        kept = [r for r in matches if readable(r)]
        personal = [r for r in matches if r not in kept]
        # A room overview drops motion sensors and the like without a word, never a door.
        if personal and (
            not overview
            or not kept
            or any(names.is_position_entity(r) or rooms.is_opening(r) for r in personal)
        ):
            result.notes += [n for n in _personal_notes(personal) if n not in result.notes]
        if not kept and matches:
            personal_names += 1
            continue  # personal, not "missing": the note says why there is no line
        matches = kept
        if index is not None and not found.wide:
            matches, cut = _of_that_name(matches)
            cuts += cut
        if not matches:
            result.not_found.append(label)
            continue
        picked.append((label, name, matches))
        listed.update(r.entity_id for r in matches)

    if left := len(unplaced - listed):
        result.notes.append(_unplaced_note(left))
    if all_windows and states is not None:
        result.notes += _windows_note(index, states, readable)
    # A question about one room is about that room alone.
    whole_house = index is not None and not room and rooms.asks_for_all(asked)
    if doors_meant and not room and states is not None:
        now_open, more, personal = _open_now(index, states, readable)
        result.open_now = [
            state_mod.state_line(
                r,
                states[r.entity_id],
                tz,
                now,
                reg.area_name_of(r.entity_id) if reg is not None else None,
                started=index.started,
            )
            for r in now_open
        ]
        if more:
            result.notes.append(f"{more} more things are open or offline")
        if now_open or said > 1 or whole_house or not picked:
            # "Front door, alarm": is the house locked up?
            result.notes += [n for n in _personal_notes(personal) if n not in result.notes]
            hidden = list(index.hidden)
    wide = wide or whole_house
    failed: HouseReadError | None = None
    if wide and states is not None:  # every line from one instant, open things first
        exact: dict[names.EntityRef, bool] = {}
        for label, name, matches in picked:
            present = [r for r in matches if r.entity_id in states]
            if not present:
                result.not_found.append(label)
            for ref in present:
                exact[ref] = exact.get(ref, False) or (
                    # A camera's own name, "Front Door", is no answer to "is it locked?".
                    ref.domain != "camera" and rooms.is_exact(name, ref)
                )
        chosen, left = _choose(
            exact, states, doors_first=whole_house or any(map(rooms.asks_of_an_opening, asked))
        )
        for ref in chosen:
            area = reg.area_name_of(ref.entity_id) if reg is not None else None
            result.lines.append(
                state_mod.state_line(ref, states[ref.entity_id], tz, now, area, unit, index.started)
            )
        if left:
            result.notes.append(_cut_note(left))
        picked = []

    result.notes += dict.fromkeys(cuts)
    result.notes += _hidden_note(list(dict.fromkeys(hidden)))
    seen: set[str] = set()
    not_listed: set[str] = set()
    for label, _name, matches in picked:
        for ref in matches:
            if ref.entity_id in seen:
                continue
            if len(result.lines) >= names.MAX_SUMMARY_LINES:
                not_listed.add(ref.entity_id)
                continue
            if deadline - time.monotonic() < 1.0:
                if label not in result.not_read:
                    result.not_read.append(label)
                break
            try:
                read = client.state(ref.entity_id, deadline=deadline)
            except HouseReadError as exc:
                if exc.code == "not_found":
                    client.drop_index()
                    if label not in result.not_found:
                        result.not_found.append(label)
                    continue
                if exc.code in ("deadline", "too_large"):
                    if label not in result.not_read:
                        result.not_read.append(label)
                    break
                if exc.code == "auth":
                    raise
                failed = exc  # one bad read must not discard what the others answered
                if label not in result.not_read:
                    result.not_read.append(label)
                continue
            seen.add(ref.entity_id)
            if (
                index is None and read.name
            ):  # read by id with no index: the name comes from the read
                ref = names.EntityRef(ref.entity_id, read.name, ref.domain, None, ref.rank)
            result.lines.append(
                state_mod.state_line(
                    ref,
                    read,
                    tz,
                    now,
                    temperature_unit=unit,
                    started=getattr(index, "started", None),
                )
            )
    if not_listed:
        result.notes.append(_cut_note(len(not_listed)))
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


def _cameras_for(
    said: str,
    areas: tuple[str, ...],
    index: dict[str, names.EntityRef],
    reg: registry_mod.Registry | None,
    frigate: FrigateClient,
    excluded: tuple[str, ...],
    deadline: float,
    *,
    quiet_too: bool,
) -> list[str]:
    """The cameras of *areas*, or else named by *said* (excluded cameras are never named).

    ``quiet_too``: a list made from recent events misses a camera that saw nothing lately, so
    the ``camera.`` entities of the room (the index holds no excluded one) are asked for too.
    A list that can't be read raises: that is not the same as no camera.
    """
    cams, source = frigate.known_cameras(deadline=deadline)
    if quiet_too and source == "recent_events":
        listed = {"_".join(names.normalise(c)) for c in cams}
        cams = [*cams] + [
            slug
            for eid in index
            if eid.startswith("camera.") and (slug := eid.split(".", 1)[1]) not in listed
        ]
    barred = {c.lower() for c in excluded}
    return [
        c for c in cams if c.lower() not in barred and rooms.camera_in(c, said, areas, index, reg)
    ]


def _camera_note(exc: HouseReadError, conn: connection.FrigateConnection | None) -> str:
    if exc.code == "tls" and conn is not None and conn.tls_cert_pem:
        return NOTE_PIN
    return _CAMERA_NOTES.get(exc.code, NOTE_CAMERAS)


def _history_ids(entity_ids: list[str], index: dict[str, names.EntityRef]) -> tuple[list, int]:
    """Whose history to read, and how many numeric sensors are left out.

    The log carries every change of a thing that has states, but none of a numeric sensor, so
    with more ids than the history read takes it goes to the sensors.
    """
    if len(entity_ids) <= MAX_HISTORY_ENTITIES:
        return entity_ids, 0
    numeric = [
        e
        for e in entity_ids
        if index[e].domain == "sensor"
        and index[e].device_class not in ("enum", "timestamp", "date")
        and not names.is_handle(index[e])
    ]
    return numeric[:MAX_HISTORY_ENTITIES], max(0, len(numeric) - MAX_HISTORY_ENTITIES)


def read_timeline(
    window: str | None = None,
    about: str | None = None,
    start: str | None = None,
    end: str | None = None,
    *,
    room: str | None = None,
    room_hint: str | None = None,
    now: datetime | None = None,
    speaker_view: bool = False,
) -> compaction.TimelineResult:
    """What happened in a period, compacted. ``windows.BadWindow`` on unusable arguments.

    ``about`` and ``room`` are understood as in :func:`read_state`. A question about a room or
    a thing that leaves no entity reads no log at all: a log read without ids is the whole house.
    ``speaker_view`` keeps only rows about things ``speaker_readable`` accepts and reads no
    camera at all: a person, car or animal at a camera is presence (D-H4).
    """
    first_names = member_first_names() if speaker_view else frozenset()
    conn = connection.load_home_assistant()
    excluded = connection.load_excluded_cameras()
    deadline = time.monotonic() + TIMELINE_DEADLINE_SEC
    now = now or datetime.now(timezone.utc)
    ha = HAClient(conn)
    tz, tz_name, _unit = _zone(ha, deadline)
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

    about = (about or "").strip()
    room = (room or "").strip()
    reg = None
    if about or room or speaker_view:
        reg = registry_mod.load(conn, deadline=deadline - _REGISTRY_HEADROOM_SEC)
    area_names = _area_names(reg)
    said_about, room, room_hint = rooms.unscoped(about, room, room_hint, index, reg)
    if index:  # "in the house", "everything": the whole home, never the speaker's room
        about = said_about
    labels = [t for t in names.normalise(about) if t in names.FRIGATE_LABELS]
    said = rooms.content(names.normalise(about))
    label_only = bool(said) and all(t in names.FRIGATE_LABELS for t in said)

    if not about and not room:
        notes += _hidden_note(list(getattr(index, "hidden", ())))
    entity_ids: list[str] = []
    cameras: list[str] = []
    cameras_failed = False
    missing: list[str] = []  # asked for and not found, though a camera of the room is read
    in_room = False  # a question about one room: never all cameras
    if about or room:
        thing = "" if label_only and room else about
        found = rooms.Found(status="not_found")
        if index:
            found = rooms.find(thing, room, room_hint, index, reg)
        refs = list(found.refs)
        if speaker_view:
            refs = [r for r in refs if speaker_readable(r, first_names, area_names)]
        if found.wide:
            refs.sort(
                key=lambda r: (not rooms.is_exact(thing, r), not _is_door(r), r.rank, r.entity_id)
            )
        else:
            refs, cut = _of_that_name(refs)
            notes += cut
        notes += _hidden_note(_hidden_by(thing, room, room_hint, index, reg))
        in_room = bool(room) or bool(found.areas and not (found.from_hint or found.loose))
        entity_ids = [r.entity_id for r in refs[:MAX_ROOM_LOG_ENTITIES]]
        # NOTE: "driveway person" keeps only the label; a camera named alongside a label is not
        # looked for, so person events from every camera come back.
        if frigate is not None and (in_room or entity_ids or not labels):
            try:
                cameras = _cameras_for(
                    room if in_room else about,
                    found.areas if in_room else (),
                    index,
                    reg,
                    frigate,
                    excluded,
                    deadline,
                    quiet_too=in_room,
                )
            except HouseReadError as exc:
                cameras_failed = True
                notes.append(_camera_note(exc, frigate_conn))
        # A room that is not an area may still name a camera ("driveway").
        if not (found.status == "no_such_room" and cameras):
            notes += _room_notes(found, room, reg)
        unplaced = _unplaced_ids(found, speaker_view, first_names, area_names)
        left = 0 if label_only else len(unplaced - {r.entity_id for r in refs})
        if left:  # not beside "was anyone in the living room?"
            notes.append(_unplaced_note(left))
        camera_word = bool(set(names.normalise(names.fold(about))) & _CAMERA_WORDS)
        personal_label = speaker_view and label_only and in_room
        if speaker_view and (
            personal_label or (not entity_ids and (found.refs or labels or camera_word))
        ):
            personal = compaction.compact(
                [], window=win, cameras="not_asked", notes=[*notes, NOTE_PERSONAL]
            )
            personal.personal_only = True
            return personal
        if in_room and labels and not cameras and not cameras_failed and not speaker_view:
            notes.append(NOTE_NO_CAMERA)
        not_found = [room if found.status == "no_such_room" else _asked_words(about, room)]
        if not entity_ids and not cameras and (in_room or not labels):
            return compaction.compact(
                [],
                window=win,
                cameras="unreachable" if cameras_failed else "not_asked",
                notes=notes,
                not_found=not_found,
            )
        if index and in_room and thing and not found.refs:
            if not (labels or camera_word or found.overview):
                missing = not_found
        if len(refs) > MAX_ROOM_LOG_ENTITIES:
            where = " in this room" if in_room else ""
            notes.append(f"only the {MAX_ROOM_LOG_ENTITIES} main things{where} were read")

    entity_only = bool(entity_ids) and not labels and not cameras
    # The whole house's log: only when nothing was asked, or just a kind of detection.
    whole_house = not room and (not about or label_only)
    logbook: list = []
    history: list = []
    events: list = []
    at_least = False

    try:
        if entity_ids or whole_house:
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
    history_ids, unread = _history_ids(entity_ids, index)
    if unread:
        notes.append(f"the history of {unread} more sensors wasn't read")
    if history_ids:
        try:
            history = ha.history(win.start_utc, win.end_utc, history_ids, deadline=deadline)
        except HouseReadError as exc:
            if exc.code == "auth":
                raise
            notes.append("the history of that thing couldn't be read")

    if speaker_view:
        logbook, history = _speaker_filter_rows(logbook, history, index, first_names, area_names)
        notes.append(NOTE_PERSONAL)
    cameras_state = "not_asked" if speaker_view else frigate_state
    if frigate is not None and (entity_only or (in_room and not cameras)):
        cameras_state = "unreachable" if cameras_failed else "not_asked"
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
            if (note := _camera_note(exc, frigate_conn)) not in notes:
                notes.append(note)
    # NOTE: timeline lines don't say which room a thing is in, unlike the lines of a state answer.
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
        not_found=missing,
    )


def _frigate_configured_but_off() -> bool:
    from services import credential_tiers

    try:
        return credential_tiers.household_get_record(connection.FRIGATE) is not None
    except Exception:  # noqa: BLE001
        return False


__all__ = ["read_state", "read_timeline", "HouseNotConnected", "HouseReadError"]
