# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Labels such as ``[PERSON_1]`` in place of real values, and the way back (LUM-1126).

Pure text functions: no database, no network, no logging. ``services/cleaned_question.py``
decides what is hidden; this module gives each hidden value one label for a whole chat
(:class:`LabelBook`), finds further mentions the cleaner missed (:func:`find_mentions`) and
puts the values back into a streamed answer (:class:`Restorer`).

Two rules matter more than a pretty answer:

* a real value is never put into a web address, because a trick document can make the online
  model write a link that carries a label;
* a label Core does not know reads "name missing". It is never guessed.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from functools import lru_cache

NAME_MISSING = "[name missing]"

# Cleaner type -> the word the online model reads. An unknown type is hidden too.
# "CHOSEN" is a word the member asked to hide.
_KIND_OF_TYPE = {"CHOSEN": "HIDDEN", "MONEY": "AMOUNT", "HOUSEHOLD": "NAME", "OTHER": "HIDDEN"}
_SAME_WORD = (
    "PERSON",
    "ADDRESS",
    "PLACE",
    "ORGANISATION",
    "BIRTH_DATE",
    "PHONE",
    "EMAIL",
    "URL",
    "USERNAME",
    "BANK_ACCOUNT",
    "CARD",
    "ID_NUMBER",
    "NUMBER",
    "PLATE",
)
KINDS: tuple[str, ...] = (*_SAME_WORD, *dict.fromkeys(_KIND_OF_TYPE.values()))
# Longest first, so that ID_NUMBER wins over NUMBER. Underscores may come back escaped.
_KIND = "(?:{})".format(
    "|".join(
        k.replace("ORGANISATION", "ORGANI[SZ]ATION").replace("_", r"(?:\\?_|[ ]|-)")
        for k in sorted(KINDS, key=len, reverse=True)
    )
)
_B = r"(?<![^\W_])"  # a word starts here; "_" counts as a border
_E = r"(?![^\W_])"

_LABEL = re.compile(
    rf"\\?\[[ ]?(?P<k1>{_KIND})S?(?:[ ]|\\?_|-|\#){{0,3}}(?P<n1>\d{{1,4}})(?P<s1>'?s)?[ ]?\\?\]"
    r"(?P<t1>s(?![^\W_]))?"
    rf"|{_B}(?P<k2>(?-i:{_KIND}))\\?_(?P<n2>\d{{1,4}})(?P<t2>s)?{_E}",
    re.IGNORECASE,
)
_ALREADY_THERE = re.compile(
    rf"\\?\[[ ]?(?P<k1>{_KIND})S?(?:[ ]|\\?_|-|\#){{0,3}}(?P<n1>\d+)[ ]?\\?\]"
    rf"|{_B}(?P<k2>(?-i:{_KIND}))\\?_(?P<n2>\d+)",
    re.IGNORECASE,
)

# Words of a person's name that say nothing on their own.
_TITLES = frozenset(
    (
        "mr mrs ms miss dr prof sir herr herrn frau hr fr von van der den de la le di da del "
        "zu zur und and the"
    ).split()
)
_WORD = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*")
# Titles that say who is meant: a "Herr" and a "Frau" of one surname are two people.
_MALE = frozenset(("mr", "herr", "hr", "herrn"))
_FEMALE = frozenset(("mrs", "ms", "miss", "frau", "fr"))


def kind_of(item_type: str) -> str:
    if item_type in _KIND_OF_TYPE:
        return _KIND_OF_TYPE[item_type]
    return item_type if item_type in _SAME_WORD else "HIDDEN"


def defuse(text: str) -> str:
    """``text`` with anything that looks like one of our labels written as ``(PERSON 1)``.

    The member sees it in the preview. Without this, a real "[PERSON_1]" in a document could
    be answered with the name another label stands for.
    """

    def plain(m: re.Match[str]) -> str:
        words = re.sub(r"[\\_\- ]+", " ", m["k1"] or m["k2"])
        return f"({words} {m['n1'] or m['n2']})"

    return _ALREADY_THERE.sub(plain, text)


def fold(value: str) -> str:
    """How two spellings of one value are compared."""
    text = unicodedata.normalize("NFC", value).casefold().strip()
    text = re.sub(r"['’]s$", "", text)
    return re.sub(r"\s+", " ", text)


def _name_words(value: str) -> frozenset[str]:
    return frozenset(w for w in _WORD.findall(fold(value)) if w not in _TITLES)


def _sexes(value: str) -> set[str]:
    """``male`` and ``female`` from every title in front of the name (both for a couple)."""
    sexes = set()
    for word in _WORD.findall(fold(value))[:-1]:  # the last word is the name, also "Herr"
        if word not in _TITLES:
            break
        if word in _MALE:
            sexes.add("male")
        if word in _FEMALE:
            sexes.add("female")
    return sexes


def _clash(a: set[str], b: set[str]) -> bool:
    # The same couple written twice is no clash; a couple and one of the two is.
    return a != b and (("male" in a and "female" in b) or ("female" in a and "male" in b))


@dataclass
class Entry:
    """One hidden value: its label, the value put back, and every spelling seen."""

    label: str
    type: str
    value: str
    forms: list[str] = field(default_factory=list)

    @property
    def is_person(self) -> bool:
        return self.type == "PERSON"


class LabelBook:
    """The labels of one chat. A value keeps its label; no label is ever given twice."""

    def __init__(self, entries: Iterable[Entry] = ()) -> None:
        self.entries: dict[str, Entry] = {}
        self._by_form: dict[tuple[str, str], str] = {}
        self._last: dict[str, int] = {}
        for entry in entries:
            self.add(entry)

    def add(self, entry: Entry) -> None:
        """Take over a saved entry. The first owner of a label keeps it."""
        m = re.fullmatch(r"\[([A-Z_]+)_(\d+)\]", entry.label)
        if m is None or m[1] not in KINDS or entry.label in self.entries:
            return
        self.entries[entry.label] = Entry(
            entry.label, entry.type, entry.value, list(dict.fromkeys([entry.value, *entry.forms]))
        )
        self._last[m[1]] = max(self._last.get(m[1], 0), int(m[2]))
        for form in self.entries[entry.label].forms:
            self._by_form.setdefault((m[1], fold(form)), entry.label)

    def label_for(self, item_type: str, text: str) -> str:
        """The label of a value that is not a person's name (see :meth:`label_people`)."""
        kind = kind_of(item_type)
        known = self._by_form.get((kind, fold(text)))
        if known is not None:
            self._note_form(known, text)
            return known
        return self._new(kind, item_type, text)

    def _new(self, kind: str, item_type: str, text: str) -> str:
        self._last[kind] = self._last.get(kind, 0) + 1
        label = f"[{kind}_{self._last[kind]}]"
        self.entries[label] = Entry(label, item_type, text, [text])
        self._by_form[(kind, fold(text))] = label
        return label

    def _note_form(self, label: str, text: str) -> None:
        entry = self.entries[label]
        if text not in entry.forms:
            entry.forms.append(text)
        self._by_form.setdefault((kind_of(entry.type), fold(text)), label)

    def label_people(self, texts: Sequence[str], groups: Sequence[Sequence[str]] = ()) -> None:
        """Give each name in ``texts`` (in order of appearance) a label.

        ``groups`` are the household's people, each with every name they go by. A shorter or
        longer spelling joins a person only when **exactly one** known person fits: a surname
        that two of them share gets a label of its own, because putting back the wrong first
        name is worse than one label too many. A "Mrs" never joins a person who has a "Mr",
        nor the other way round, nor a full name without a title when someone of that surname
        has the other title. A form that already has a label keeps it.
        """
        people: list[dict] = [
            {
                "words": {_name_words(f) for f in e.forms},
                "sexes": set().union(*map(_sexes, e.forms)),
                "label": e.label,
            }
            for e in self.entries.values()
            if e.is_person
        ]
        by_label = {p["label"]: p for p in people}
        for group in groups:
            words = {w for w in map(_name_words, group) if w}
            if not words:
                continue
            sexes = set().union(*map(_sexes, group))
            same = [p for p in people if p["words"] & words and not _clash(sexes, p["sexes"])]
            if len(same) == 1:
                same[0]["words"] |= words
                same[0]["sexes"] |= sexes
            elif not same:
                people.append({"words": words, "sexes": sexes, "label": None})
        wanted = list(dict.fromkeys(t for t in texts if t.strip()))
        whose: dict[str, dict] = {}
        for text in wanted:
            known = self.label_of_person(text)
            if known in by_label:
                whose[text] = by_label[known]
        # Longer names first, then those with a title, so that a bare surname is read last.
        rest = [t for t in wanted if t not in whose]
        for text in sorted(rest, key=lambda t: (-len(_name_words(t)), not _sexes(t))):
            words, sexes = _name_words(text), _sexes(text)
            free = [p for p in people if not _clash(sexes, p["sexes"])]
            fits = [p for p in free if words in p["words"]]
            if not fits and words:
                fits = [
                    p
                    for p in free
                    if any(words < w or (len(w) > 1 and w < words) for w in p["words"])
                ]
            # "Herr Meier" next to "Frau Anna Meier" need not be the "Lisa Meier" who is left.
            if (
                len(fits) == 1
                and not fits[0]["sexes"]
                and any(
                    _clash(sexes, p["sexes"]) and any(words <= w for w in p["words"])
                    for p in people
                )
            ):
                fits = []
            if len(fits) == 1:
                whose[text] = fits[0]
                fits[0]["words"].add(words)
                fits[0]["sexes"] |= sexes
            else:
                whose[text] = {"words": {words}, "sexes": sexes, "label": None}
                people.append(whose[text])
        for text in wanted:
            person = whose[text]
            if person["label"] is None:
                person["label"] = self._new("PERSON", "PERSON", text)
            else:
                self._note_form(person["label"], text)

    def label_of_person(self, text: str) -> str | None:
        return self._by_form.get(("PERSON", fold(text)))


# ── further mentions ─────────────────────────────────────────────────────────


def _letters(text: str) -> str:
    return "".join(c for c in text if c.isalnum())


def _ends_in_initial(form: str) -> bool:
    """ "Tom A": that last letter must not take in "Tom asked" or "Tom a book"."""
    words = form.split()
    return len(words) > 1 and len(words[-1].rstrip(".")) == 1 and words[-1][0].isalpha()


@lru_cache(maxsize=4096)
def _pattern(
    form: str, person: bool, any_size: bool, chosen: bool = False
) -> re.Pattern[str] | None:
    form = unicodedata.normalize("NFC", form).strip()
    size = len(_letters(form))
    if size == 0 or (size < 3 and not person and not any_size):
        return None  # "3" or "a" everywhere would hide the whole text and protects nobody
    if form.isascii() and re.fullmatch(r"[\d\s.,/()+\-]+", form) and size >= 6:
        return re.compile(_B + r"[\s.,/()\-]{0,2}".join(re.sub(r"\D", "", form)) + _E)
    words = [re.escape(w) for w in form.split()]
    initial = person and _ends_in_initial(form)
    if initial:
        words[-1] = f"(?-i:{words[-1]})"  # in its own case
    start = _B if form[0].isalnum() else ""
    end = ""
    if form[-1].isalnum():
        # With an added "s" too: "Annas" for a person, "Oslos" for a word the member chose.
        plural = (person and not initial) or (chosen and size >= 3)
        end = r"(?=s?(?![^\W_]))" if plural else _E
    return re.compile(start + r"\s+".join(words) + end, re.IGNORECASE)


@lru_cache(maxsize=4096)
def _word_pattern(word: str) -> re.Pattern[str]:
    return re.compile(_B + re.escape(word) + r"(?=s?(?![^\W_]))", re.IGNORECASE)


def find_mentions(text: str, entry: Entry, *, short_words: bool = False) -> list[tuple[int, int]]:
    """Every place of ``entry`` in ``text`` (NFC), also inside longer words.

    For a person, each capitalised word of the name counts too (three letters or more; two
    with ``short_words``, used for people the household knows).
    """
    found: list[tuple[int, int]] = []
    for form in entry.forms:
        chosen = entry.type == "CHOSEN"
        pattern = _pattern(form, entry.is_person, chosen, chosen)
        if pattern:
            found += [m.span() for m in pattern.finditer(text)]
        if not (entry.is_person and _ends_in_initial(form)):
            found += _run_together(text, form, entry.is_person)
    if entry.is_person:
        least = 2 if short_words else 3
        words = {w for f in entry.forms for w in _WORD.findall(unicodedata.normalize("NFC", f))}
        words |= {half for w in words for half in re.split(r"[^\w]+", w)}  # Asante-Boyle
        for word in words:
            if len(word) < least or word.casefold() in _TITLES or not word[0].isupper():
                continue
            for m in _word_pattern(word).finditer(text):
                if m[0][0].isupper():
                    found.append(m.span())
    return found


def full_places(text: str, entry: Entry) -> list[tuple[int, int]]:
    """Where the value stands in full, whatever its length; not single words of a name."""
    patterns = (_pattern(form, entry.is_person, True) for form in entry.forms)
    return [m.span() for p in patterns if p for m in p.finditer(text)]


@lru_cache(maxsize=32)
def _flat(text: str) -> tuple[str, list[int]]:
    """The letters and digits of ``text`` in lower case, and where each one stands."""
    return (
        "".join(c.casefold() for c in text if c.isalnum()),
        [i for i, c in enumerate(text) if c.isalnum() for _ in c.casefold()],
    )


def _run_together(text: str, form: str, person: bool) -> list[tuple[int, int]]:
    """Places where the value is there without its spaces and signs ("margaretoyelaran@…")."""
    wanted = _letters(unicodedata.normalize("NFC", form)).casefold()
    if len(wanted) < 6:
        return []
    flat, at = _flat(text)
    out = []
    pos = flat.find(wanted)
    while pos >= 0:
        start, end = at[pos], at[pos + len(wanted) - 1] + 1
        last = end
        while start > 0 and text[start - 1].isalnum():
            start -= 1
        while end < len(text) and text[end].isalnum():
            end += 1
        if person and text[last:end] == "s":
            end = last  # "Annas", "Stefan Meiers": as everywhere else, the "s" stays
        out.append((start, end))
        pos = flat.find(wanted, pos + 1)
    return out


def still_there(text: str, entry: Entry) -> bool:
    """The last look: does ``text`` still hold the value? Written apart from the search above.

    ``text`` comes with the labels taken out.
    """
    folded = unicodedata.normalize("NFC", text).casefold()
    squeezed = _letters(folded)
    tokens = set(re.split(r"[\W_]+", folded))
    names = {
        t.casefold()
        for t in re.split(r"[\W_]+", unicodedata.normalize("NFC", text))
        if t[:1].isupper()
    }
    for form in entry.forms:
        plain = unicodedata.normalize("NFC", form).casefold()
        flat = _letters(plain)
        if entry.is_person:
            for word in re.split(r"[\W_]+", unicodedata.normalize("NFC", form)):
                key = word.casefold()
                if len(word) >= 3 and word[0].isupper() and key not in _TITLES:
                    if names & {key, key + "s"}:
                        return True
        if len(flat) >= 6:
            if flat in squeezed:
                return True
        elif len(flat) >= 3 and any(c in plain for c in "$€£"):
            # "$500" is not the "500" of "500 g": the sign belongs to the value.
            signed = r"\s*".join(map(re.escape, "".join(plain.split())))
            if re.search(rf"(?<!\d){signed}(?!\d)", folded):
                return True
        elif len(flat) >= 3 or (entry.is_person and len(flat) == 2):
            words = [w for w in re.split(r"[\W_]+", plain) if w]
            if len(words) == 1 and words[0] in tokens:
                return True
            if len(words) > 1 and " ".join(words) in " ".join(re.split(r"[\W_]+", folded)):
                return set(words) <= tokens
    return False


def without_labels(text: str) -> str:
    return re.sub(r"\[[A-Z_]+_\d+\]", " \x00 ", text)


# ── the way back ─────────────────────────────────────────────────────────────

# "\0" stands for a label here. Anything that a browser or a chat page could turn into a link.
_ADDRESS = re.compile(
    r"//|\\\\|www\.|\]\(|https?:|ftp:|mailto:|tel:|sms:|data:|javascript:"
    r"|(?:src|href|url)\s*[=(]|[^\s@]@[^\s@]|\d{1,3}(?:\.\d{1,3}){3}"
    r"|[\w\0-]\.(?:(?-i:[a-z]{2,})(?![a-zA-Z])|[^\W\d_]{2,}(?=[/:?#]))",
    re.IGNORECASE,
)
_TAG = re.compile(r"<[A-Za-z/!?\\][^>]*>?")
# A Markdown link definition, "[x]: address", at the start of a line, and what may become one.
_DEFINITION = re.compile(r" {0,3}(\[(?:[^\]\\]|\\.)*\]):")
_MAY_DEFINE = re.compile(r" {0,3}(?:\[(?:[^\]\\]|\\.)*\]?)?")
_MAX_LINE_START = 1_000  # longer than any definition's name
_OPEN_LABEL = re.compile(r"\[[A-Za-z0-9 \\_\-#]{0,24}$")
_MAX_HELD = 2_000
_PIECE = re.compile(
    rf"(?:\\?\[[ ]?{_KIND}S?(?:[ ]|\\?_|-|\#){{0,3}}\d{{1,4}}[ ]?\\?\]|\S)+|\s+", re.I
)


def looks_like_address(text: str) -> bool:
    # Also as Markdown and HTML read it: "https\\:\\/\\/" and "&#47;&#47;" are "//" there.
    read = re.sub(r"\\([^\w\s])", r"\1", html.unescape(text))
    return any(_ADDRESS.search(t) for t in (text, unicodedata.normalize("NFKC", read)))


class Restorer:
    """Puts the values back into an answer that arrives in pieces.

    Whatever the pieces, the result is the same as for the whole text: text is held until the
    unbroken run it stands in has ended, because only then is it clear whether a label is
    part of an address. One instance per answer.
    """

    def __init__(self, entries: Iterable[Entry]) -> None:
        self._values = {e.label: e.value for e in entries}
        self._held = ""
        self._until: str | None = None  # inside "](" … ")" or "<" … ">", up to the line end
        self._long = False
        self._start: str | None = ""  # the line so far, while it can still be a definition
        self._address_next = False

    def feed(self, chunk: str) -> str:
        self._held += chunk
        out = ""
        if self._long:
            m = re.search(r"\s", self._held)
            if m is None:
                out, self._held = self._held, ""
                return out
            out, self._held, self._long = self._held[: m.start()], self._held[m.start() :], False
        cut = self._cut()
        if cut:
            ready, self._held = self._held[:cut], self._held[cut:]
            out += self._restore(ready)
        elif len(self._held) > _MAX_HELD:
            # An endless run, perhaps a link: labels in it and in the rest of its line stay.
            ready, self._held, self._long = self._held, "", True
            self._until = "\n"
            out += ready
        return out

    def flush(self) -> str:
        rest, self._held = self._held, ""
        if self._long:
            return rest
        return self._restore(rest)

    def _cut(self) -> int:
        for i in range(len(self._held) - 1, -1, -1):
            c = self._held[i]
            if c == "\n" or (
                c.isspace() and not _OPEN_LABEL.search(self._held[max(0, i - 30) : i])
            ):
                return i + 1
        return 0

    def _restore(self, text: str) -> str:
        out = []
        for m in _PIECE.finditer(text):
            piece = m[0]
            if piece.isspace():
                if "\n" in piece:
                    self._until = None
                    self._start = piece.rpartition("\n")[2]
                elif self._start is not None:
                    self._start += piece
                out.append(piece)
            else:
                out.append(self._placed(piece))
        return "".join(out)

    def _placed(self, run: str) -> str:
        """Labels stay labels in the address of a link definition."""
        address = run if self._address_next else ""
        self._address_next = False
        if self._start is not None:
            self._start += run
            found = _DEFINITION.match(self._start)
            if found and not _LABEL.fullmatch(found[1]):
                address = self._start[found.end() :]
                self._address_next = not address
            if (
                found
                or len(self._start) > _MAX_LINE_START
                or not _MAY_DEFINE.fullmatch(self._start)
            ):
                self._start = None
        restored = self._run(run)  # also when it stays: it may open a tag or a link
        # A label with only punctuation around it is not an address.
        return run if re.search(r"[^\W_]", _LABEL.sub("", address)) else restored

    def _run(self, run: str) -> str:
        if self._until is not None:
            end = run.find(self._until)
            if end < 0:
                return run
            self._until = None
            return run[: end + 1] + (self._run(run[end + 1 :]) if run[end + 1 :] else "")
        opened = run.rfind("](")
        if opened >= 0 and ")" not in run[opened:]:
            self._until = ")"
        tags = [m.span() for m in _TAG.finditer(run)]
        if tags and not run[tags[-1][0] : tags[-1][1]].endswith(">"):
            self._until = ">"
        labels = list(_LABEL.finditer(run))
        if not labels:
            return run
        if looks_like_address(_LABEL.sub("\0", run)):
            return run
        if len(labels) > 1 and any(looks_like_address(self._value(m) or "") for m in labels):
            return run  # an address that is itself hidden, with a name stuck to it
        out, at = [], 0
        for m in labels:
            out.append(run[at : m.start()])
            in_tag = any(a <= m.start() < b for a, b in tags)
            out.append(m[0] if in_tag else self._put_back(m))
            at = m.end()
        out.append(run[at:])
        return "".join(out)

    def _value(self, m: re.Match[str]) -> str | None:
        number = m["n1"] or m["n2"]
        if not number:
            return None
        kind = re.sub(r"[\\_\- ]+", "_", m["k1"] or m["k2"]).upper().replace("IZATION", "ISATION")
        return self._values.get(f"[{kind}_{int(number)}]")

    def _put_back(self, m: re.Match[str]) -> str:
        value = self._value(m)
        if value is None:
            return NAME_MISSING
        value = re.sub(r"\s+", " ", value).strip()
        # A value out of a document must not become a link or a tag of its own.
        value = re.sub(r"([\[\]<>`])", r"\\\1", value)
        if m["s1"] or m["t1"] or m["t2"]:
            return value + ("'" if value[-1:].casefold() in ("s", "x", "z", "ß") else "s")
        return value


def restore(text: str, entries: Iterable[Entry]) -> str:
    """The whole text at once."""
    r = Restorer(entries)
    return r.feed(text) + r.flush()
