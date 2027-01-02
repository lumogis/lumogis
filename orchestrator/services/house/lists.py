# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The household's to-do lists, as Home Assistant holds them (LUM-1198).

Home Assistant is the only store; Lumogis keeps no copy. Names come from the REST states, items
from the WebSocket (``todo/item/list``, which a non-admin token may ask). A write is checked by
``off_limits.check_list_call`` and posted by the one writer, ``ha_write``.

Nothing here logs an item, a list name or the address.

NOTE: the two private WebSocket helpers of ``registry`` are reused as they are; a rename there
fails ``test_house_lists``.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from services.house import connection
from services.house import ha_write
from services.house import names
from services.house import off_limits
from services.house import registry as registry_mod
from services.house.connection import HomeAssistantConnection
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.errors import HouseWriteError
from services.house.ha_client import HAClient
from services.house.off_limits import CallSpec
from services.house.off_limits import Refusal

_log = logging.getLogger(__name__)

MAX_LISTS = 20
MAX_ITEMS_SHOWN = 300
MAX_ITEM_CHARS = 200
MAX_NEW_ITEMS = 10
BUDGET_SEC = 8.0
WRITE_BUDGET_SEC = 15.0
ITEMS_TTL_SEC = 2.0
LOCK_WAIT_SEC = 2.0
#: Time that must be left to start a post: the write slot's two seconds of waiting and the
#: writer's own one second minimum, with room. Less, and nothing is sent.
POST_ROOM_SEC = 3.5
FEATURE_ADD = 1
FEATURE_UPDATE = 4

_SHOPPING_LIST_ID = "todo.shopping_list"
_KINDS = {
    "shopping": frozenset({"shopping", "grocery", "groceries", "einkauf", "einkaufs"}),
    "todo": frozenset({"todo", "task", "tasks", "aufgaben"}),
}
_NAME_SUFFIXES = ("liste", "zettel", "list")  # longest first
# Emoji sequences need these two format characters.
_ALLOWED_FORMAT = frozenset("\u200c\u200d")


@dataclass(frozen=True)
class ListItem:
    uid: str | None
    text: str
    done: bool


@dataclass(frozen=True)
class HouseList:
    entity_id: str
    name: str
    can_add: bool
    can_tick: bool
    readable: bool
    items: tuple[ListItem, ...]  # open items in Home Assistant's order, then ticked ones


@dataclass(frozen=True)
class AddResult:
    added: tuple[str, ...]
    already: tuple[str, ...]
    list_name: str


class ListNotFound(Exception):
    """No such list in Home Assistant."""


class ListReadOnly(Exception):
    """The list cannot be changed: Home Assistant's features, its state or the admin's list."""


class ItemGone(Exception):
    """The item to tick is not on the list any more."""


class ListWriteStopped(Exception):
    """Some of the items did not get through.

    ``unclear`` was sent and not answered; ``not_sent`` never left. ``code`` is a
    ``HouseWriteError`` code, ``busy`` or ``deadline``.
    """

    def __init__(
        self,
        added: tuple[str, ...],
        already: tuple[str, ...],
        unclear: str | None,
        not_sent: tuple[str, ...],
        code: str,
        list_name: str,
    ) -> None:
        super().__init__(code)
        self.added = added
        self.already = already
        self.unclear = unclear
        self.not_sent = not_sent
        self.code = code
        self.list_name = list_name


# -- names ----------------------------------------------------------------------------------


def _folded(name: str) -> str:
    """A list name for matching: folded, without "list"/"Liste"/"Zettel" and separators."""
    text = "".join(names.normalise(names.fold(name)))
    for suffix in _NAME_SUFFIXES:
        if text.endswith(suffix):
            return text[: -len(suffix)]
    return text


def kind_of_name(name: str) -> str | None:
    """``"shopping"``, ``"todo"`` or ``None`` for a list name or what a member called it."""
    folded = _folded(name)
    return next((kind for kind, words in _KINDS.items() if folded in words), None)


def _is_shopping(lst: HouseList) -> bool:
    return lst.entity_id == _SHOPPING_LIST_ID or kind_of_name(lst.name) == "shopping"


def resolve(name: str, lists: Sequence[HouseList]) -> HouseList | tuple[HouseList, ...] | None:
    """The list a member means: the full name, then the folded one, else the named kind."""
    wanted = _folded(name)
    if not wanted:
        return None
    # "Shopping" and "Shopping list" fold to the same word. The English command leaves out the
    # "list" the member did say, so the name that has it comes first.
    for full in (f"{name} list".casefold(), name.casefold()):
        exact = [lst for lst in lists if lst.name.casefold() == full]
        if len(exact) == 1:
            return exact[0]
    found = [lst for lst in lists if _folded(lst.name) == wanted]
    if not found:
        kind = kind_of_name(name)
        if kind == "shopping":
            found = [lst for lst in lists if _is_shopping(lst)]
        elif kind:
            found = [lst for lst in lists if kind_of_name(lst.name) == kind]
    if not found:
        return None
    return found[0] if len(found) == 1 else tuple(found)


# -- reading --------------------------------------------------------------------------------

_state_lock = threading.Lock()  # guards ``_cache`` and ``_generation``
_read_lock = threading.Lock()  # pollers that arrive together share one read
#: connection digest -> (when, lists or the ``HouseReadError`` code of a failed read)
_cache: dict[str, tuple[float, tuple[HouseList, ...] | str]] = {}
_generation = 0


def _clear() -> None:
    """Forget what was read; a read that is running now is not kept either."""
    global _generation
    with _state_lock:
        _generation += 1
        _cache.clear()


connection.register_cache_clearer(_clear)


def _digest(conn: HomeAssistantConnection) -> str:
    return hashlib.sha256(f"{conn.base_url}\0{conn.token}".encode()).hexdigest()


def _cached(key: str) -> tuple[HouseList, ...] | None:
    with _state_lock:
        hit = _cache.get(key)
    if hit is None or time.monotonic() - hit[0] >= ITEMS_TTL_SEC:
        return None
    if isinstance(hit[1], str):
        raise HouseReadError(hit[1])
    return hit[1]


def _items(result: object) -> tuple[ListItem, ...]:
    rows = result.get("items") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        raise HouseReadError("bad_response")
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        uid, summary = row.get("uid"), row.get("summary")
        items.append(
            ListItem(
                uid if isinstance(uid, str) and uid else None,
                summary if isinstance(summary, str) else "",
                row.get("status") == "completed",
            )
        )
    return tuple(sorted(items, key=lambda i: i.done))  # stable: Home Assistant's order stays


def _read_items(
    conn: HomeAssistantConnection, ids: list[str], deadline: float
) -> dict[str, tuple[ListItem, ...] | None]:
    """One WebSocket session, one ``todo/item/list`` a list; ``None`` = that list was refused.

    A refused sign-in or a dropped socket raises: it must never read as "the list is empty".
    """
    out: dict[str, tuple[ListItem, ...] | None] = {}
    try:
        with registry_mod._signed_in(conn, deadline) as ws:
            if ws is None:
                raise HouseReadError("unreachable")
            for number, entity_id in enumerate(ids, 1):
                result = registry_mod._command(
                    ws, number, "todo/item/list", deadline, entity_id=entity_id
                )
                out[entity_id] = None if result is None else _items(result)
    except HouseReadError:
        raise
    except Exception as exc:  # noqa: BLE001 - refused, timed out, dropped, bad frame
        _log.warning("house: the to-do lists could not be read (%s)", type(exc).__name__)
        raise HouseReadError("unreachable") from None
    return out


def _fetch(conn: HomeAssistantConnection) -> tuple[HouseList, ...]:
    deadline = time.monotonic() + BUDGET_SEC
    states = HAClient(conn).todo_states(deadline=deadline)
    admin_ids = ha_write.admin_off_limits_ids()
    found: list[tuple[str, str, int, bool]] = []
    for s in states:
        entity_id = s["entity_id"]
        attrs = s.get("attributes") if isinstance(s.get("attributes"), dict) else {}
        name = attrs.get("friendly_name")
        if not (isinstance(name, str) and name.strip()):
            name = entity_id.split(".", 1)[1].replace("_", " ")
        features = attrs.get("supported_features")
        features = features if type(features) is int else 0
        # An unavailable list answers ``todo/item/list`` with no items, not an error.
        available = s.get("state") != "unavailable"
        found.append((entity_id, name, features, available, entity_id not in admin_ids))
    found.sort(
        key=lambda f: (
            not (f[0] == _SHOPPING_LIST_ID or kind_of_name(f[1]) == "shopping"),
            f[1].casefold(),
            f[0],
        )
    )
    found = found[:MAX_LISTS]
    items = _read_items(conn, [f[0] for f in found], deadline) if found else {}
    out = []
    for entity_id, name, features, available, allowed in found:
        got = items[entity_id] if available else None
        out.append(
            HouseList(
                entity_id,
                name,
                can_add=available and allowed and bool(features & FEATURE_ADD),
                can_tick=available and allowed and bool(features & FEATURE_UPDATE),
                readable=got is not None,
                items=got or (),
            )
        )
    return tuple(out)


def _fetch_and_store(conn: HomeAssistantConnection, key: str) -> tuple[HouseList, ...]:
    with _state_lock:
        began = _generation

    def store(value: tuple[HouseList, ...] | str) -> None:
        with _state_lock:
            if began == _generation:  # nothing was written while this read ran
                _cache[key] = (time.monotonic(), value)

    try:
        lists = _fetch(conn)
    except HouseReadError as exc:
        store(exc.code)
        raise
    store(lists)
    return lists


def read_lists(*, fresh: bool = False) -> tuple[HouseList, ...]:
    """Every to-do list with all its items, shopping lists first.

    Cached two seconds per connection; ``fresh`` (every write) reads anew. Raises
    :class:`HouseNotConnected`, :class:`HouseReadError` or :class:`HouseBusy`.
    """
    conn = connection.load_home_assistant()
    key = _digest(conn)
    if fresh:
        return _fetch_and_store(conn, key)
    hit = _cached(key)
    if hit is not None:
        return hit
    if not _read_lock.acquire(timeout=LOCK_WAIT_SEC):
        raise HouseBusy()
    try:
        hit = _cached(key)
        return hit if hit is not None else _fetch_and_store(conn, key)
    finally:
        _read_lock.release()


# -- writing --------------------------------------------------------------------------------


def clean_text(text: str) -> str | None:
    """An item as it will be stored: NFC, single spaces; ``None`` when it may not be stored."""
    cleaned = " ".join(unicodedata.normalize("NFC", text).split())
    if not 1 <= len(cleaned) <= MAX_ITEM_CHARS:
        return None
    for char in cleaned:
        if unicodedata.category(char) in ("Cc", "Cf", "Cs") and char not in _ALLOWED_FORMAT:
            return None
    return cleaned


def _same(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def _list_to_write(entity_id: str) -> tuple[HouseList, frozenset[str]]:
    lists = read_lists(fresh=True)
    target = next((lst for lst in lists if lst.entity_id == entity_id), None)
    if target is None:
        raise ListNotFound()
    if not target.readable:
        raise HouseReadError("unreachable")
    return target, frozenset(lst.entity_id for lst in lists)


def _post(
    service: str,
    entity_id: str,
    data: dict[str, str],
    known_ids: frozenset[str],
    deadline: float,
) -> None:
    """Check one call against the admin's list, read now, and post it once. Never retries."""
    checked = off_limits.check_list_call(
        CallSpec("todo", service, (entity_id,), data), known_ids, ha_write.admin_off_limits_ids()
    )
    if isinstance(checked, Refusal):
        raise ListReadOnly()
    try:
        ha_write.post_service(checked, deadline=deadline)
    finally:
        _clear()


def add_items(entity_id: str, texts: Sequence[str]) -> AddResult:
    """Add each text that is not already an open item, one post each.

    Raises :class:`ValueError` (text), :class:`ListNotFound`, :class:`ListReadOnly`, the read
    errors of :func:`read_lists`, or :class:`ListWriteStopped` when a post did not get through.
    """
    cleaned = [clean_text(t) for t in texts]
    if not cleaned or len(cleaned) > MAX_NEW_ITEMS or None in cleaned:
        raise ValueError("item text")
    target, known_ids = _list_to_write(entity_id)
    if not target.can_add:
        raise ListReadOnly()
    there = {_same(i.text) for i in target.items if not i.done}
    wanted: list[str] = []
    already: list[str] = []
    for text in cleaned:
        assert text is not None
        if _same(text) in there:
            already.append(text)
        else:
            there.add(_same(text))
            wanted.append(text)

    added: list[str] = []
    deadline = time.monotonic() + WRITE_BUDGET_SEC

    def stopped(code: str, at: int, *, sent: bool = False) -> ListWriteStopped:
        return ListWriteStopped(
            tuple(added),
            tuple(already),
            wanted[at] if sent else None,
            tuple(wanted[at + 1 if sent else at :]),
            code,
            target.name,
        )

    for at, text in enumerate(wanted):
        if deadline - time.monotonic() < POST_ROOM_SEC:
            raise stopped("deadline", at)
        try:
            _post("add_item", entity_id, {"item": text}, known_ids, deadline)
        except HouseWriteError as exc:
            # ``unreachable`` is also a reply lost after sending, or a 5xx: it may be there.
            raise stopped(exc.code, at, sent=exc.code in ("timeout", "unreachable")) from None
        except HouseBusy:
            raise stopped("busy", at) from None
        except (HouseReadError, HouseNotConnected):
            if not added:
                raise
            raise stopped("unreachable", at) from None
        except ListReadOnly:
            if not added:
                raise
            raise stopped("rejected", at) from None
        added.append(text)
    return AddResult(tuple(added), tuple(already), target.name)


def set_done(entity_id: str, uid: str, done: bool) -> None:
    """Tick or untick one item. The status is explicit, so a repeat does no harm."""
    target, known_ids = _list_to_write(entity_id)
    if not target.can_tick:
        raise ListReadOnly()
    if not any(item.uid == uid for item in target.items):
        raise ItemGone()
    status = "completed" if done else "needs_action"
    deadline = time.monotonic() + WRITE_BUDGET_SEC
    _post("update_item", entity_id, {"item": uid, "status": status}, known_ids, deadline)


__all__ = [
    "AddResult",
    "HouseList",
    "ItemGone",
    "ListItem",
    "ListNotFound",
    "ListReadOnly",
    "ListWriteStopped",
    "add_items",
    "clean_text",
    "kind_of_name",
    "read_lists",
    "resolve",
    "set_done",
]
