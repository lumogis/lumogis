# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which devices a command means (LUM-1214). The rule behind the rules: when in doubt, ask.

Pure: no I/O. Two steps, because a group can only be judged on fresh facts: :func:`pick` reads
the words against the name index and the rooms, :func:`settle` then looks at groups, the count
("the light", "both") and which device it can only be.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from typing import Literal

from services.house import names
from services.house import off_limits
from services.house import registry
from services.house import rooms
from services.house import steps
from services.house.off_limits import EntityFacts

Status = Literal["ok", "which_one", "not_found", "say_which", "too_many"]
Want = Literal["one", "both", "all"]
_Index = dict[str, names.EntityRef]


@dataclass(frozen=True)
class Recent:
    """The devices just talked about: ``switched``, or only ``offered`` in a "which one".
    ``asked``: offered in this very turn, so the person has not answered yet; ``own_words``:
    but the person had said what this command names."""

    ids: tuple[str, ...]
    how: Literal["switched", "offered", "asked"]
    own_words: bool = False


@dataclass(frozen=True)
class Part:
    """The devices for one device or kind of a list."""

    ids: tuple[str, ...]
    want: Want = "one"
    how: Literal["named", "kind"] = "named"
    area: str | None = None  # a group may not reach outside it; ``None``: it may
    decide: bool = True  # with several and ``want=one``, may the one that is on be taken?


@dataclass(frozen=True)
class Picked:
    status: Status
    parts: tuple[Part, ...] = ()
    choices: tuple[str, ...] = ()  # for "which one", all of them, best first
    missing: bool = False  # one part of a list was not found


@dataclass(frozen=True)
class Settled:
    ids: tuple[str, ...] = ()
    which_one: tuple[str, ...] = ()
    left_out: tuple[tuple[str, str], ...] = ()  # (group, why it is left alone)


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


# -- the word table (folded) ----------------------------------------------------------------

_BOTH = ("both of them", "both", "the two", "beide", "beiden", "die beiden", "die zwei")
_BOTH += ("alle beide", "those two")
_ALL = ("all of them", "them all", "it all", "all", "every", "each", "alle", "alle davon")
_ALL += ("alles davon",)
_THEM = ("them", "these", "those", "they", "sie", "diese")
_IT = frozenset(("it", "that", "this", "that one", "this one", "es", "ihn", "das", "den", "die"))
_POINTING = _set("these those both beide beiden diese")
_THAT = _set("that this")  # beside a kind word: "that lamp", one device
_POLITE = _set("yes ja please bitte")
# Which way, said after the device: the action says it already ("Rollo runter", "Licht aus").
_DIRECTIONS = _set("off on up down aus an runter herunter hoch rauf zu auf")
_LEVELS = _set("volume brightness lautstarke helligkeit")  # nothing said but the action's kind
# Words that take something out. Read on the raw text: folded, "außer" is "au" and "er".
# "Bis auf 80" is a target, not an exception.
_TAKES_OUT = re.compile(
    r"\b(?:except|exception|excluding|without|but|not|apart from|aside from|other than"
    r"|leave|leaving|keep|außer|ausser|ohne|nicht|bis auf(?!\s+\d)|abgesehen"
    r"|ausnahme|ausgenommen|aber"
    r"|lass|lasse|bleib|bleibt|bleiben)\b",
    re.IGNORECASE,
)
# The clear ones, looked for in the person's own sentence: "it's not bright enough" has none.
_EXCEPTS = re.compile(
    r"\b(?:except|excluding|apart from|other than|außer|ausser|bis auf(?!\s+\d)|ausgenommen)\b",
    re.IGNORECASE,
)
_ARTICLES = _set("the a an my der die das den dem ein eine einen einem einer")
# All that a person's sentence may hold beside a device's name, for that name to settle
# "which one": one plain command ("please set ... to 20 percent"), with at most one word of each
# kind. Anything else asks.
_PLAIN = [
    _set(names.fold(words))
    for words in (
        "set turn switch put make dim change open close start stop pause play mach mache schalt "
        "schalte stell stelle dimm setz setze",
        "on off up down an aus ein auf zu ab darker brighter louder quieter warmer cooler faster "
        "slower dunkler heller lauter leiser",
        "percent prozent degrees grad",
    )
]
_FILLER = (_ARTICLES - {"an"}) | _set(
    "please bitte can could you kannst du hey okay ok lumogis to bit etwas now"
)
# Why it is said, before the command: "It's too dark in here, ".
_LEAD_IN = re.compile(
    r"^\W*(?:it\W?s|it is|es ist|hier ist es) (?:too|so|very|zu|sehr) \w+"
    r"(?: (?:in here|here|hier drin|hier|now|jetzt))*\b(?!\s+to\b)",
    re.IGNORECASE,
)
_PHRASES = sorted(
    [
        (p.split(), flag)
        for flag, said in (("both", _BOTH), ("all", _ALL), ("them", _THEM))
        for p in said
    ],
    key=lambda x: -len(x[0]),
)
_PLURALS = _set(
    "lights lamps fans blinds shutters curtains shades covers heaters thermostats tvs "
    "televisions lichter lampen ventilatoren rollos jalousien vorhange heizungen"
)
_HERE = ("this room", "diesem raum", "diesem zimmer", "diesen raum", "dieser raum", "here", "hier")

# The kinds of rooms.KINDS a command can be about; the others are sensors and openings.
_COMMAND_KINDS = {k: k for k in "light blind heating fan switch media vacuum".split()}
_COMMAND_KINDS["temperature"] = "heating"
_KIND_OF_WORD = {
    w: _COMMAND_KINDS[k.key]
    for k in reversed(rooms.KINDS)
    if k.key in _COMMAND_KINDS
    for w in k.words
}
_KIND = {k.key: k for k in rooms.KINDS}
_DOMAIN_OF_KIND = {
    "switch": "switch",
    "fan": "fan",
    "heating": "climate",
    "blind": "cover",
    "media": "media_player",
    "vacuum": "vacuum",
}
_NEVER_ALL = ("switch", "vacuum")  # a socket may feed a freezer
_ONE_PER_HOME = ("heating", "vacuum")  # with exactly one, no room is needed
# Said for one particular device: with none of them in the meant room, ask about the others.
# It also counts at the end of a compound ("Küchenradio").
_ONE_THING = _set("tv television fernseher radio speaker lautsprecher")
_LINKS = ("", "n", "s", "en", "er")  # between the parts of a German compound

_IMPLIED = {
    "set_brightness": "light",
    "set_temperature": "heating",
    "set_volume": "media",
    "set_fan_speed": "fan",
    "open": "blind",
    "close": "blind",
    "stop": "blind",
    "play": "media",
    "pause": "media",
    "start_cleaning": "vacuum",
    "return_to_base": "vacuum",
}
_LEADING_ARTICLE = re.compile(r"^(?:the|a|an|my)\s+", re.IGNORECASE)
_TOKEN = re.compile(r"[a-z0-9]+|[,&]")


def kind_words(domain: str) -> frozenset[str]:
    """What people call a device of this domain, English and German."""
    key = next((k for k, d in _DOMAIN_OF_KIND.items() if d == domain), domain)
    said = _KIND[key].words if key in _KIND else frozenset()
    return rooms.DEVICE_WORDS.get(domain, frozenset()) | said


def match(
    entity: str,
    pool: _Index,
    domains: Sequence[str],
    *,
    limit: int | None = names.MAX_PER_NAME,
) -> list[names.EntityRef]:
    """``names.resolve`` on the name, then, when that finds nothing, on the name without the
    words for a kind of device ("the kitchen light" for a light called "Kitchen"). A word is
    dropped only for entities of its own kind, so "study fan" never means the study light. A
    name that is only such words ("the light") means everything of that kind in the pool."""
    refs = names.resolve([entity], pool, fold_text=True, limit=limit)[entity]
    if refs:
        return refs
    tokens = names.normalise(names.fold(entity))
    found: list[names.EntityRef] = []
    for domain in domains:
        kind = kind_words(domain)
        rest = [t for t in tokens if t not in kind]
        if len(rest) == len(tokens):
            continue
        own = {k: r for k, r in pool.items() if r.domain == domain}
        if not rest:
            found += sorted(own.values(), key=lambda r: (r.rank, r.entity_id))
        elif own:
            query = " ".join(rest)
            found += names.resolve([query], own, fold_text=True, limit=limit)[query]
    found.sort(key=lambda r: (r.rank, r.entity_id))
    return found[:limit]


# -- reading the words ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Words:
    flags: frozenset[str]  # "both", "all", "them", "it", "pointing"
    kinds: tuple[str, ...]
    kind_said: tuple[str, ...]  # the words that said the kinds
    name: tuple[str, ...]  # words that are none of the table, a kind or filler
    query: str  # what a name is matched with: the kind words and the name words


def _without_direction(words: list[str]) -> list[str]:
    """*words* without the direction word at their end, unless nothing else is left."""
    return words[:-1] if len(words) > 1 and words[-1] in _DIRECTIONS else words


def _read(words: list[str], *, full: bool = False) -> _Words:
    """``full``: the words may be a device's full name, so a direction word stays."""
    flags: set[str] = set()
    if words and set(words) <= _POLITE:  # "yes": the one that was offered
        return _Words(frozenset({"it"}), (), (), (), "")
    words = [w for w in words if w not in _POLITE]
    if not full:
        words = _without_direction(words)
    whole = " ".join(words)
    if whole in _IT or " ".join(w for w in words if w not in ("in", "im", "the")) in _IT:
        return _Words(frozenset({"it"}), (), (), (), "")
    used: set[int] = set()
    for phrase, flag in _PHRASES:
        found = names.positions(words, phrase) - used
        if len(found) and len(found) % len(phrase) == 0:
            flags.add(flag)
            used |= found
    used |= {i for i, w in enumerate(words) if w in _LEVELS}
    used |= {i for i, w in enumerate(words) if w in ("of", "vom", "von") and {i - 1, i + 1} & used}
    left = [w for i, w in enumerate(words) if i not in used and w not in rooms.FILLER]
    kind_said = tuple(w for w in left if w in _KIND_OF_WORD)
    if kind_said and _THAT & set(left):
        flags |= {"pointing", "that"}
        left = [w for w in left if w not in _THAT]
    if kind_said and _POINTING & set(words):
        flags.add("pointing")
    return _Words(
        frozenset(flags),
        tuple(dict.fromkeys(_KIND_OF_WORD[w] for w in kind_said)),
        kind_said,
        tuple(w for w in left if w not in _KIND_OF_WORD),
        " ".join(left),
    )


def _only_kind(words: list[str]) -> bool:
    """Only kind words, "all", "both" and filler: never one device's full name."""
    return not _read(words, full=True).name


# -- the room -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Room:
    areas: tuple[str, ...] = ()
    said: bool = False  # the person named it; else it is the speaker's
    whole: bool = False  # the whole house
    unknown: str = ""  # a room said that cannot be looked up

    @property
    def one(self) -> str | None:
        return self.areas[0] if len(self.areas) == 1 else None


def _obj_words(ref: names.EntityRef) -> set[str]:
    obj = ref.entity_id.split(".", 1)[-1]
    return set(names.normalise(names.fold(ref.name))) | set(names.normalise(names.fold(obj)))


@dataclass(frozen=True)
class _House:
    """What every step of one command reads."""

    action: str
    domains: tuple[str, ...]
    hint: str | None
    reg: registry.Registry | None
    every: _Index  # all devices of the action's domains
    pool: _Index  # without hidden, configuration and diagnostic ones
    recent: Recent | None

    def area_of(self, entity_id: str) -> str | None:
        return self.reg.area_of(entity_id) if self.reg else None

    def inside(self, ref: names.EntityRef, areas: Sequence[str]) -> bool:
        """Placed in one of *areas*, or in no room and named after one."""
        own = self.area_of(ref.entity_id)
        if own is not None:
            return own in areas
        return self.reg is not None and any(
            rooms.named_after(_obj_words(ref), None, a, self.reg) for a in areas
        )

    def here(self, room: _Room) -> _Index:
        """The part of the pool that is in the meant room; all of it when none is meant."""
        if room.whole or not room.areas:
            return self.pool
        return {k: r for k, r in self.pool.items() if self.inside(r, room.areas)}

    def narrowed(self, areas: Sequence[str]) -> tuple[str, ...]:
        return (self.hint,) if self.hint in areas else tuple(areas)

    def room_inside(self, words: list[str]) -> tuple[_Room | None, list[str]]:
        """A room said inside the words, and the words around it."""
        words = [part for w in words for part in self.compound(w)]
        for phrase in _HERE:
            if found := names.positions(words, phrase.split()):
                rest = [w for i, w in enumerate(words) if i not in found]
                areas = (self.hint,) if self.hint and self.reg else ()
                return _Room(areas, said=bool(areas)), rest
        if self.reg is None:
            return None, words
        if found_room := rooms.room_in(" ".join(words), self.reg):
            areas, rest = found_room
            return _Room(self.narrowed(areas), said=True), rest
        # "the bedroom lights": what is left may be part of a room's name.
        left = [w for w in _read(words).name]
        if not left:
            return None, words
        if self.hint and any(
            set(left) <= _obj_words(r) for r in self.pool.values() if self.inside(r, (self.hint,))
        ):
            return None, words
        areas, _, _ = rooms.named_areas(" ".join(left), None, self.reg)
        # "bedroom" is the Main Bedroom; "main" or "garden" alone is no room.
        areas = [
            a for a in areas if any(run[-1] in left for run in registry.area_words(self.reg, a))
        ]
        if not areas:
            return None, words
        return _Room(self.narrowed(areas), said=True), [w for w in words if w not in left]

    def compound(self, word: str) -> list[str]:
        """ "Küchenlampe" is the room Küche and "lampe", unless a device is called that."""
        if self.reg is None or word in _KIND_OF_WORD:
            return [word]
        for area in self.reg.areas:
            for run in registry.area_words(self.reg, area):
                start = "".join(run)
                if not word.startswith(start):
                    continue
                for link in _LINKS:
                    end = word[len(start) + len(link) :]
                    if word.startswith(start + link) and end in _KIND_OF_WORD:
                        if any(word in _obj_words(r) for r in self.every.values()):
                            return [word]
                        return [*run, end]
        return [word]

    def room_given(self, room: str, whole: bool) -> _Room:
        """The room when the words hold none: ``room``, else the speaker's."""
        if whole:
            return _Room(whole=True, said=True)
        if room:
            areas, here, _ = rooms.named_areas(room, self.hint, self.reg)
            if self.reg is not None and areas:
                return _Room(tuple(areas), said=True)
            if here:
                return _Room()
            return _Room(said=True, unknown=room)
        return _Room((self.hint,)) if self.hint and self.reg else _Room()


# -- the steps ------------------------------------------------------------------------------


def _ids(refs: Sequence[names.EntityRef]) -> tuple[str, ...]:
    return tuple(r.entity_id for r in sorted(refs, key=lambda r: (r.rank, r.entity_id)))


def _which(refs: Sequence[names.EntityRef]) -> Picked:
    if not refs:
        return Picked("not_found")
    return Picked("which_one", choices=_ids(refs))


def _ok(ids: tuple[str, ...], want: Want = "one", **kw) -> Picked:
    if len(ids) > off_limits.MAX_TARGETS:
        if want == "one":
            return Picked("which_one", choices=ids)
        return Picked("too_many")
    return Picked("ok", parts=(Part(ids, want, **kw),))


def _offered(h: _House, ref: names.EntityRef) -> bool:
    return bool(h.recent and h.recent.how == "offered" and ref.entity_id in h.recent.ids)


def _one_hit(h: _House, ref: names.EntityRef, room: _Room) -> Picked:
    """A single device found by its name."""
    if _offered(h, ref):  # just offered: the person has confirmed it
        return _ok((ref.entity_id,))
    own = h.area_of(ref.entity_id)
    elsewhere = bool(room.areas) and own is not None and own not in room.areas
    if elsewhere and room.said:
        return _which([ref])
    return _ok((ref.entity_id,), area=own if elsewhere and not room.said else room.one)


def _names_room(h: _House, ref: names.EntityRef, areas: Sequence[str]) -> bool:
    words = names.normalise(names.fold(ref.name))
    return any(names.positions(words, run) for a in areas for run in registry.area_words(h.reg, a))


def _full_name(h: _House, entity: str, words: list[str], room: _Room) -> Picked | None:
    """Step 1: the full name or id of a device. *room* is the one given beside the words: a
    room inside a full name is part of the name."""
    if _only_kind(words):
        return None
    hits: list[names.EntityRef] = []
    for said in (entity, _LEADING_ARTICLE.sub("", entity)):
        if hits := [r for r in h.every.values() if rooms.is_exact(said, r)]:
            break
    if not hits:
        return None
    if room.said and h.reg and any(_names_room(h, r, room.areas) for r in hits):
        room = h.room_given("", room.whole)  # "Kitchen radio", wherever it stands
    inside = [r for r in hits if room.whole or h.area_of(r.entity_id) in room.areas]
    if inside:
        return _ok(_ids(inside)) if len(inside) == 1 else _which(inside)
    if room.areas:
        if (query := _read(words, full=True).query) and match(
            query, h.here(room), h.domains, limit=None
        ):
            return None  # something in the meant room answers to it
    if len(hits) > 1:
        return _which(hits)
    own = h.area_of(hits[0].entity_id)
    if room.areas and room.said and own is not None and not _offered(h, hits[0]):
        return _which(hits)
    return _ok((hits[0].entity_id,))


def _remembered(h: _House, said: _Words, room: _Room) -> Picked | None:
    """Step 4: only "it", "them", "both" or "all" means what was just talked about."""
    if h.recent is None:
        return None
    refs = [h.every[i] for i in h.recent.ids if i in h.every]
    if room.said and not room.whole:
        refs = [r for r in refs if h.inside(r, room.areas)]
    if not refs:
        return None
    if h.recent.how == "asked":  # the model may not answer its own "which one"
        return _which(refs)
    if len(room.areas) > 1:
        return _which(refs)
    offered = h.recent.how == "offered"
    if "both" in said.flags:
        ask = len(refs) != 2
    elif "all" in said.flags or not offered:
        ask = False
    elif "them" in said.flags:
        ask = any(r.domain in _NEVER_ALL for r in refs)
    else:  # "it"
        ask = len(h.recent.ids) > 1
    if ask:
        return Picked("which_one", choices=tuple(r.entity_id for r in refs))
    return _ok(tuple(r.entity_id for r in refs), "all")


def _plural(said: _Words) -> bool:
    return bool(_PLURALS & set(said.kind_said))


def _several(h: _House, hits: list[names.EntityRef], said: _Words, room: _Room) -> Picked:
    """Several devices answer to a name."""
    if (_plural(said) or said.flags & {"all", "both"}) and room.one:
        if there := [r for r in hits if h.inside(r, room.areas)]:
            want: Want = "both" if "both" in said.flags else "all"
            return _ok(_ids(there), want, area=room.one)
    return _which(hits)


def _by_name(h: _House, said: _Words, room: _Room) -> Picked:
    """Step 5: words are left that name a device."""
    hits = match(said.query, h.here(room), h.domains, limit=None)
    if not hits:
        hits = match(said.query, h.pool, h.domains, limit=None)
    if not hits:
        return Picked("not_found")
    if len(hits) > 1:
        return _several(h, hits, said, room)
    return _one_hit(h, hits[0], room)


def _unknown_room(h: _House, said: _Words, room: _Room) -> Picked | None:
    """A room that cannot be looked up: by name only, never a kind alone."""
    queries = [f"{' '.join(names.normalise(names.fold(room.unknown)))} {said.query}".strip()]
    if said.name:
        queries.append(said.query)
    for query in queries:
        if hits := match(query, h.pool, h.domains, limit=None):
            return _ok((hits[0].entity_id,)) if len(hits) == 1 else _which(hits)
    return None


def _without_room_name(h: _House, ref: names.EntityRef) -> names.EntityRef:
    """*ref* without its own room's name: the relay "Light well pump" in the Light Well is no
    light."""
    if h.reg is None:
        return ref
    own = h.area_of(ref.entity_id)
    runs = [r for a in ([own] if own else h.reg.areas) for r in registry.area_words(h.reg, a)]
    cut = []
    for text in (ref.name, ref.entity_id.split(".", 1)[-1]):
        words = names.normalise(names.fold(text))
        inside = {i for run in runs for i in names.positions(words, run)}
        cut.append(" ".join(w for i, w in enumerate(words) if i not in inside))
    return replace(ref, name=cut[0], entity_id=f"{ref.domain}.{cut[1].replace(' ', '_')}")


def _members(h: _House, kind: str, index: _Index) -> list[names.EntityRef]:
    domain = _DOMAIN_OF_KIND.get(kind)  # only lights count a relay with their name
    found = [
        r for r in rooms.members(_KIND[kind], index, h.reg) if domain is None or r.domain == domain
    ]
    if kind == "light":
        lit = _KIND[kind]
        found = [r for r in found if r.domain == "light" or lit.matches(_without_room_name(h, r))]
    return found


def _by_kind(h: _House, said: _Words, room: _Room) -> Picked:
    """Step 6: a kind, only a room, or neither."""
    kinds = said.kinds
    if not kinds:
        implied = _IMPLIED.get(steps.RELATIVE.get(h.action, (h.action,))[0])
        if implied is None:
            return Picked("say_which")
        kinds = (implied,)
    if "pointing" in said.flags and h.recent:
        refs = [h.pool[i] for i in h.recent.ids if i in h.pool]
        refs = [r for r in refs if any(r in _members(h, k, h.pool) for k in kinds)]
        if room.said and not room.whole:
            refs = [r for r in refs if h.inside(r, room.areas)]
        if refs and (h.recent.how == "asked" or len(refs) > 1 and "that" in said.flags):
            return _which(refs)
        if refs and ("both" not in said.flags or len(refs) == 2):
            return _ok(_ids(refs), "all")

    everywhere = list(dict.fromkeys(r for k in kinds for r in _members(h, k, h.pool)))
    there = everywhere if not room.areas else [r for r in everywhere if h.inside(r, room.areas)]
    if room.unknown:
        # Rooms unreadable: ask. A room Home Assistant does not have: not found.
        return _which(everywhere) if h.reg is None else Picked("not_found")
    if not room.said and len(kinds) == 1 and kinds[0] in _ONE_PER_HOME and len(everywhere) == 1:
        return _ok(_ids(everywhere))
    if len(room.areas) > 1 or (len(kinds) > 1):
        return _which(there)
    if not there:
        return Picked("not_found") if room.said or not room.areas else _which(everywhere)

    if "both" in said.flags:
        want: Want = "both"
    # "das Licht" means the light of the room, however many lamps that is.
    elif said.flags & {"all", "them"} or room.whole or _plural(said) or "licht" in said.kind_said:
        want = "all"
    elif said.kinds or "it" in said.flags:
        want = "one"
    else:
        want = "all"
    if kinds[0] == "switch" or (kinds[0] in _NEVER_ALL and len(there) > 1):
        return _which(there)  # a socket found only by its kind is always asked about
    if not room.areas and not room.whole:  # no room known: one in the house, else ask
        return _ok(_ids(there), "one", how="kind", decide=False)
    return _ok(_ids(there), want, how="kind", area=room.one)


def _answering(said: _Words, index: _Index) -> list[names.EntityRef]:
    """The devices in *index* that answer to the kind word itself ("the TV")."""
    query = " ".join(said.kind_said)
    hits = names.resolve([query], index, fold_text=True, limit=None)[query]
    if hits or not set(said.kind_said) <= _ONE_THING:
        return hits
    hits = [r for r in index.values() if any(w.endswith(said.kind_said) for w in _obj_words(r))]
    return sorted(hits, key=lambda r: (r.rank, r.entity_id))


def _one_part(h: _House, entity: str, words: list[str], room: _Room, own: _Room | None) -> Picked:
    """One device or kind: steps 1 and 3 to 6."""
    inside, rest = h.room_inside(words)
    if found := _full_name(h, entity, words, own or room):
        return found
    room = inside or own or room
    said = _read(rest)
    if said.flags and not said.kinds and not said.name:
        if found := _remembered(h, said, room):
            return found
    if room.unknown:
        if said.query and (found := _unknown_room(h, said, room)):
            return found
        return Picked("not_found") if said.name else _by_kind(h, said, room)
    if said.name:
        if len(room.areas) > 1:
            return _which(match(said.query, h.here(room), h.domains, limit=None))
        return _by_name(h, said, room)
    # "the TV" is the device with TV in its name before it is every player.
    named = said.kinds and "light" not in said.kinds and not _plural(said)
    if named and not room.whole and len(room.areas) <= 1:
        hits = _answering(said, h.here(room))
        if not hits and set(said.kind_said) <= _ONE_THING:
            far = _answering(said, h.pool)
            if len(far) == 1 and _offered(h, far[0]):
                return _ok((far[0].entity_id,))
            if far:
                return _which(far)
        # A socket's kind word doesn't say which one, also when only one has it in its name.
        if len(hits) == 1 and (said.kinds[0] != "switch" or _offered(h, hits[0])):
            return _one_hit(h, hits[0], room)
        if hits and said.kinds[0] in _NEVER_ALL:
            return _which(hits)
        if hits:
            return _several(h, hits, said, room)
    return _by_kind(h, said, room)


def _split(entity: str, reg: registry.Registry | None) -> list[list[str]]:
    """The parts of a list, never cut inside a room's name or alias."""
    tokens = _TOKEN.findall(names.fold(entity))
    words = [t for t in tokens if t not in ",&"]
    inside: set[tuple[int, int]] = set()  # (word, word) held together by a room's name
    for area in reg.areas if reg else ():
        for run in registry.area_words(reg, area):
            for at in range(len(words) - len(run) + 1):
                if words[at : at + len(run)] == run:
                    inside |= {(i, i + 1) for i in range(at, at + len(run) - 1)}
    parts: list[list[str]] = [[]]
    n = 0  # words seen
    for token in tokens:
        if token in (",", "&", "and", "und"):
            is_word = token not in ",&"
            gap = (n - 1, n)
            if gap in inside:
                if is_word:
                    parts[-1].append(token)
            else:
                parts.append([])
            n += is_word
        else:
            parts[-1].append(token)
            n += 1
    parts = [p for p in parts if not set(p) <= _POLITE]
    if len(parts) > 1 and parts[0][0] in ("both", "beide"):
        parts[0] = parts[0][1:]
    return [p for p in parts if p]


def _list(h: _House, parts: list[list[str]], room: _Room) -> Picked:
    """Step 2: each part on its own."""
    last = [w for w in parts[-1] if w not in _POLITE]
    last = [part for w in _without_direction(last) for part in h.compound(w)]
    last_room, around = h.room_inside(last)
    # "the fan and the lights in the bedroom": only a room at the very end is meant for all.
    shared = last_room if last_room and around[-1:] != last[-1:] else None
    last_kind = _read(around).kind_said
    first_kind = _read(h.room_inside(parts[0])[1]).kind_said
    results = []
    for words in parts:
        own, rest = h.room_inside(words)
        read = _read(rest)
        if own and not (read.kinds or read.name or read.flags):  # "… and the living room"
            words = [*words, *first_kind]
        got = _one_part(h, " ".join(words), words, room, shared)
        if got.status in ("not_found", "say_which") and last_kind:
            if not _read(h.room_inside(words)[1]).kinds:
                words = [*words, *last_kind]
                got = _one_part(h, " ".join(words), words, room, shared)
        results.append(got)
    return _joined(results)


def _joined(results: list[Picked]) -> Picked:
    """The picks for the parts of one command as one."""
    found: list[Part] = []
    missing = False
    for got in results:
        if got.status == "not_found":
            missing = True
        elif got.status != "ok":
            return got
        else:
            found += got.parts
    if not found:
        return Picked("not_found")
    if len({i for p in found for i in p.ids if p.want != "one"}) > off_limits.MAX_TARGETS:
        return Picked("too_many")
    return Picked("ok", parts=tuple(found), missing=missing)


def _several_rooms(h: _House, room: str) -> list[_Room]:
    """ "kitchen and living room": each of them, when all are rooms Lumogis knows."""
    said = [h.room_given(" ".join(p), False) for p in _split(room, h.reg)]
    return said if len(said) > 1 and not any(r.unknown for r in said) else []


def _takes_out(text: str, index: _Index, pattern: re.Pattern[str] = _TAKES_OUT) -> bool:
    """ "All lights except the hall": a word that takes something out, outside a full name."""
    text = text.lower()
    for ref in index.values():
        if pattern.search(ref.name):
            text = text.replace(ref.name.lower(), " ")
    return pattern.search(text) is not None


def said_by_person(entity: str, utterance: str) -> bool:
    """Whether every word of *entity*, articles aside, is in the person's sentence."""
    words = set(names.normalise(names.fold(entity))) - _ARTICLES
    return words <= set(names.normalise(names.fold(utterance)))


def _name_words(text: str) -> set[str]:
    """The words of a name, articles aside, "lights" as "light"."""
    words = set(names.normalise(names.fold(text))) - _ARTICLES
    return {"light" if w == "lights" else w for w in words}


def _one_plain_command(words: list[str], action: str) -> bool:
    """Nothing but one command: a second verb, "off" and "on", "it", "here", "and" or any word
    that isn't known may belong to something else."""
    numbers = [w for w in words if w.isdigit()]
    words = [w for w in words if not w.isdigit() and w not in _FILLER]
    if len(numbers) > (action.startswith("set_") or action in steps.RELATIVE):
        return False
    return all(sum(w in kind for w in words) <= 1 for kind in _PLAIN) and all(
        any(w in kind for kind in _PLAIN) for w in words
    )


def named_in_sentence(
    entity: str, room: str | None, utterance: str, index: _Index, action: str
) -> str | None:
    """Instead of "which one": the one device whose full name stands in the person's sentence
    (the longest name wins), when the rest of it is one plain command and the model passed only
    words of that name, as *entity* and as *room*. ``None``: ask."""
    said = names.normalise(names.fold(_LEAD_IN.sub("", utterance)))
    found: dict[str, set[int]] = {}
    for entity_id, ref in index.items():
        name = names.normalise(names.fold(ref.name))
        if not _only_kind(name) and (at := names.positions(said, name)):
            found[entity_id] = at
    longest = [i for i, at in found.items() if not any(at < other for other in found.values())]
    if len(longest) != 1:
        return None
    ref = index[longest[0]]
    if not _one_plain_command(
        [w for i, w in enumerate(said) if i not in found[ref.entity_id]], action
    ):
        return None
    passed = _name_words(entity)
    if not passed or not passed | _name_words(room or "") <= _name_words(ref.name):
        return None
    if ref.domain not in off_limits.ACTION_DOMAINS.get(action, ()):
        return None
    return ref.entity_id


def pick(
    entity: str,
    action: str,
    room: str | None,
    hint: str | None,
    index: _Index,
    reg: registry.Registry | None,
    recent: Recent | None = None,
) -> Picked:
    """The devices the words mean for this action, per part of a list, or what to ask.

    *hint* is the area of the speaker the command was said at.
    """
    got = _pick(entity, action, room, hint, index, reg, recent)
    # The model may not answer its own "which one" by naming one of the devices.
    if recent and recent.how == "asked" and not recent.own_words:
        if any(i in recent.ids for p in got.parts for i in p.ids):
            return Picked("which_one", choices=recent.ids)
    return got


def _pick(
    entity: str,
    action: str,
    room: str | None,
    hint: str | None,
    index: _Index,
    reg: registry.Registry | None,
    recent: Recent | None,
) -> Picked:
    domains = off_limits.ACTION_DOMAINS.get(action, ())
    every = {k: r for k, r in index.items() if r.domain in domains}
    if not every:
        return Picked("not_found")
    unseen = (reg.skip | reg.diagnostic) if reg else frozenset()
    pool = {k: r for k, r in every.items() if k not in unseen}
    h = _House(action, domains, hint, reg, every, pool, recent)

    entity, room = (entity or "").strip(), (room or "").strip()
    if _takes_out(f"{entity}, {room}", every):
        return Picked("say_which")  # nothing: what is left out could be switched instead
    # "everything" is not "the whole house"; only words such as "everywhere" are.
    plain = " ".join(
        w for w in entity.split() if names.fold(w) not in ("everything", "anything", "alles")
    )
    text, room, kept = rooms.unscoped(plain, room, "kept", index, reg)
    whole = kept is None and not room
    if kept is None:
        entity = text
    given = h.room_given(room, whole)

    words = names.normalise(names.fold(entity))
    if found := _full_name(h, entity, words, given):
        return found
    parts = _split(entity, reg)
    if len(parts) > 1:
        return _list(h, parts, given)
    if given.unknown and not h.room_inside(words)[0]:
        if each := _several_rooms(h, room):
            return _joined([_one_part(h, entity, words, r, None) for r in each])
    return _one_part(h, entity, words, given, None)


# -- groups, the count, and the one it can only be ------------------------------------------


def leaves(entity_id: str, facts: Mapping[str, EntityFacts], depth: int = 0) -> list[str]:
    """The devices under a group, itself when it is none."""
    f = facts.get(entity_id)
    if f is None or f.members is None or depth > off_limits.MAX_GROUP_DEPTH:
        return [entity_id]
    return [leaf for m in f.members for leaf in leaves(m, facts, depth + 1)]


def _below(entity_id: str, facts: Mapping[str, EntityFacts], depth: int = 0) -> set[str]:
    """Every entity under a group, inner groups included."""
    f = facts.get(entity_id)
    if f is None or f.members is None or depth > off_limits.MAX_GROUP_DEPTH:
        return set()
    return set(f.members).union(*(_below(m, facts, depth + 1) for m in f.members))


def drops_exception(
    utterance: str, ids: Sequence[str], facts: Mapping[str, EntityFacts], index: _Index
) -> bool:
    """The person left something out, and the command would still switch several devices: the
    model may have dropped the exception."""
    if len({leaf for i in ids for leaf in leaves(i, facts)}) < 2:
        return False
    return _takes_out(utterance, index, _EXCEPTS)


def settle(
    picked: Picked,
    facts: Mapping[str, EntityFacts],
    reg: registry.Registry | None,
    action: str,
    refused: Callable[[str], str | None],
    *,
    lasting: bool = False,
) -> Settled:
    """The devices of an ``ok`` pick, judged on fresh facts. *refused* says why a group may
    not be operated (the same check as for any device), ``None`` when it may.

    ``lasting`` (an automation, ADR 454): which lamp is on now says nothing about tonight, so
    "which of several" is asked, never settled by it."""
    out: list[str] = []
    left_out: list[tuple[str, str]] = []
    for part in picked.parts:
        is_group = {i for i in part.ids if i in facts and facts[i].members is not None}
        ids: list[str] = []
        for i in part.ids:
            if i in is_group and (reason := refused(i)):
                left_out.append((i, reason))
            else:
                ids.append(i)
        dropped: list[str] = []
        for group in [i for i in ids if i in is_group]:
            below = _below(group, facts)
            outside = bool(part.area and reg) and any(
                reg.area_of(m) not in (None, part.area) for m in below
            )
            if part.how == "named" and outside:
                return Settled(which_one=(group,))
            if part.how == "kind" and (outside or below & set(ids)):
                dropped.append(group)
        ids = [i for i in ids if i not in dropped]
        if not ids and dropped:
            return Settled(which_one=tuple(dropped))
        if ids and part.want == "both" and len(ids) != 2:
            return Settled(which_one=tuple(ids))
        if part.want == "one" and len(ids) > 1:
            one = steps.only_one(action, ids, facts) if part.decide and not lasting else None
            if one is None:
                return Settled(which_one=tuple(ids))
            ids = [one]
        if action in steps.RELATIVE:  # a step must not switch on a group's dark lamps
            ids = [leaf for i in ids for leaf in leaves(i, facts)]
        out += ids
    return Settled(ids=tuple(dict.fromkeys(out)), left_out=tuple(dict.fromkeys(left_out)))
