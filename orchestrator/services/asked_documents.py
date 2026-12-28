# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The file a question asks for by name, for a model that cannot call ``search_files``.

Word rules decide whether a question asks for a file at all, so an everyday question starts
no lookup and is sent as before: a sentence has to *start* like a request ("find my…",
"what does my… say", "wo ist mein…") and name something. A written file name
("lease.pdf") counts anywhere in the sentence. English and German only.

Which documents carry a name is decided by ``services/document_names``; this module only
narrows its results, so that a near name ("Anna's passport" for "Passport.pdf") or another
year or month brings nothing.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass

from services.chat_attachments import beginning_and_passages
from services.chat_attachments import library_text
from services.chat_attachments import one_line_name
from services.context_budget import estimate_tokens
from services.context_budget import truncate_text
from services.document_names import EXTENSIONS
from services.document_names import EXTRA_STOP
from services.document_names import NameHit
from services.document_names import find_by_name
from services.document_names import split_words
from services.document_scope import VisibleDocument
from services.query_words import STOP_WORDS
from services.routing import DataClass
from services.routing import classify_paths
from services.tool_result_scanner import scan_chunk

import config

_log = logging.getLogger(__name__)

MAX_DOCUMENTS = 2
MAX_QUESTION_WORDS = 40
MAX_QUESTION_CHARS = 1_000
_MAX_NAME_RUN = 5
# High, so that newer mailed files of the same name cannot push out the person's own.
_LOOKUP_LIMIT = 200
_MAX_TEXT_CHARS = 40_000
_SECOND_DOCUMENT_TOKENS = 200
_TWO_DOCUMENTS_FROM_TOKENS = 600


@dataclass(frozen=True)
class AskedDocument:
    doc: VisibleDocument
    name: str  # shown name, one line
    text: str  # what goes in, already cut
    fragment: str  # the name line and the text, as they go into the block


@dataclass(frozen=True)
class AskedNames:
    words: tuple[str, ...]  # the file as the person calls it: ("lease", "agreement")
    more: tuple[str, ...]  # other content words of that sentence: ("pets",)
    reading: bool  # asks what is in it, not where it is
    shows_file: bool = True  # a file word, or a kind of document ("car" is neither)
    numbers: frozenset[int] = frozenset()  # of that sentence
    months: frozenset[int] = frozenset()
    written: tuple[str, ...] = ()  # a written file name: the words up to its extension


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _phrases(*phrases: str) -> tuple[tuple[str, ...], ...]:
    """Phrases as word tuples, the longest first ("search for" before "search")."""
    return tuple(sorted((tuple(p.split()) for p in phrases), key=len, reverse=True))


_GREETINGS = _words("good morning evening guten morgen tag")
_COURTESY = _GREETINGS | _words(
    "hey hi hello ok okay thanks please can could would you i want need to like d just now "
    "am m lumogis hallo danke bitte kannst könntest würdest du ich möchte will mal doch"
)
_MY = _words("my our mein meine meinen meinem meiner meines unser unsere unseren unserem unserer")
_THE = _words("the der die das den dem")
# "Summarise this letter" points at something in the chat, not at a file.
_POINTING = _words("this that diese dieser dieses diesen diesem")
_A = _words("a an ein eine einen einem einer eines")
_DETERMINERS = _MY | _THE
_FILE_WORDS = _words(
    "file files document documents pdf pdfs doc docs attachment attachments "
    "datei dateien dokument dokumente unterlagen"
)
_ABOUT = _words("about on for with called named über zu mit namens")
_NAME_SKIP = _words(
    "please latest newest new old recent current last neueste neuesten neuester neuestes "
    "letzte letzten letzter letztes aktuelle aktuellen aktueller aktuelles neue neuen neuer "
    "neues alte alten alter altes"
)
_SAY_VERBS = _words("say mention contain state include")
_FIND_VERBS = _words("finden suchen raussuchen öffnen zeigen")
_LAST_READ_VERBS = _words("vorlesen zusammenfassen übersetzen")
_NAME_END = (
    STOP_WORDS
    | EXTRA_STOP
    | _SAY_VERBS
    | _FIND_VERBS
    | _LAST_READ_VERBS
    | _DETERMINERS
    | _POINTING
    | _words(
        "do does did if so no yes he she his her their your please ich du er sie es wir ihr "
        "ein eine einen einem einer und oder aber ist sind war hat habe haben was wo wer wie "
        "wann warum in im am an auf aus bei mit von vom zu zum zur für über nach bitte mal "
        "nicht noch auch dass wenn zusammen vor today now again saved stored heute jetzt "
        "wieder gespeichert abgelegt darf etwas raus soll kann muss"
    )
)
_KINDS = _words(
    "cv resume lease contract agreement passport licence license certificate invoice receipt "
    "bill statement policy insurance warranty manual letter will report form tax payslip visa "
    "id thesis plan budget presentation transcript quote lebenslauf zeugnis brief bescheid"
)
_KIND_ENDINGS = tuple(
    "vertrag rechnung ausweis pass versicherung police anleitung quittung urkunde "
    "bescheinigung schein".split()
)
# May be said beside a name's own words: "my passport scan" is "Passport.pdf".
_ALSO_SAID = _words("scan copy kopie")
_MONTHS = {
    word: number
    for number, words in enumerate(
        (
            "january januar jänner jan",
            "february februar feb",
            "march märz mär mar mrz",
            "april apr",
            "may mai",
            "june juni jun",
            "july juli jul",
            "august aug",
            "september sept sep",
            "october oktober oct okt",
            "november nov",
            "december dezember dec dez",
        ),
        start=1,
    )
    for word in words.split()
}
_SUBJECTS = _words("i you we they he she it")  # "I may need it"

# The shapes a request starts with.
_SAYS_BEFORE = _phrases(
    "what does it say in",
    "what is written in",
    "what is in",
    "what s in",
    "tell me what is in",
    "tell me what s in",
    "according to",
    "was steht in",
    "was sagt",
    "steht in",
    "laut",
)
_SAYS_WITH_ARTICLE = _phrases("was steht im", "steht im")  # "im" is "in dem"
_SAYS_AROUND = _phrases("what does", "does")  # the say verb follows the name
_WHERE = _phrases(
    "where is",
    "where s",
    "where are",
    "where did i put",
    "where did i save",
    "wo ist",
    "wo sind",
    "wo liegt",
    "wo finde ich",
    "wo habe ich",
    "where can i find",
)
_HAVE = _phrases("do i have", "have i got", "is there", "habe ich", "gibt es")
_HAVE_A = _words("a an any ein eine einen")
_READ = _phrases(
    "read",
    "summarise",
    "summarize",
    "review",
    "proofread",
    "translate",
    "give me a summary of",
    "lies",
    "lese",
    "fass",
    "fasse",
    "übersetze",
)
_READ_FILLERS = _words("me mir bitte mal")
_COMMAND = _phrases(
    "find",
    "open",
    "show",
    "locate",
    "search",
    "search for",
    "look for",
    "pull up",
    "bring up",
    "finde",
    "such",
    "suche",
    "suche nach",
    "öffne",
    "zeig",
    "zeige",
    "get",
    "give me",
    "look up",
    "looking for",
    "t find",  # "can't find"
    "couldn t find",
    "cannot find",
    "help me find",
    "do you have",
    "gib",
    "brauche",
    "hast du",
)
_COMMAND_FILLERS = _words("me us up all mir uns bitte mal doch alle")
_BEFORE_LAST_VERB = _words("bitte mal doch")

_BEFORE_A_FILE_NAME = (
    _NAME_END
    | _NAME_SKIP
    | _FILE_WORDS
    | (_COURTESY - _GREETINGS)  # "good will.pdf" is not "will.pdf"
    | _words("check explain")
    | {w for phrase in _COMMAND + _READ + _SAYS_BEFORE + _WHERE for w in phrase}
)

_YEAR = re.compile(r"(19|20)\d\d")
_SENTENCE_END = re.compile(r"\n|(?<=[.!?])(?=\s|$)")
_EXTENSION = re.compile(rf"\.(?:{'|'.join(sorted(EXTENSIONS))})(?!\w)")
# After "proofread my letter": the text itself, behind a colon or on a further line.
_TEXT_FOLLOWS = re.compile(r":(?!\d|//)\s*\S|\n\s*\S")


def _at(tokens: list[str], i: int) -> str:
    return tokens[i] if i < len(tokens) else ""


def _after(tokens: list[str], i: int, phrases: tuple[tuple[str, ...], ...]) -> int | None:
    """The index after the phrase that starts at ``i``, or ``None``."""
    for phrase in phrases:
        if tuple(tokens[i : i + len(phrase)]) == phrase:
            return i + len(phrase)
    return None


def _skip(tokens: list[str], i: int, words: frozenset[str]) -> int:
    while _at(tokens, i) in words:
        i += 1
    return i


def _counts(word: str) -> bool:
    """Single letters are dropped everywhere (the "s" of "what's") unless they are digits."""
    return word.isdigit() or (len(word) > 1 and any(c.isalnum() for c in word))


def _name_at(tokens: list[str], i: int) -> tuple[list[str], int]:
    """The name that starts at ``i`` and the index of the first word after it."""
    after_my = _at(tokens, i - 1) in _MY
    i = _skip(tokens, i, _NAME_SKIP)
    name: list[str] = []
    if after_my and _at(tokens, i) == "will":  # "my will" is a document
        name.append("will")
        i += 1
    while i < len(tokens) and len(name) < _MAX_NAME_RUN:
        word = tokens[i]
        if word in _SUBJECTS and not _at(tokens, i + 1).isdigit():  # "my CV, I need it"
            break
        if word not in _FILE_WORDS and _counts(word):
            if word in _NAME_END:
                break
            name.append(word)
        i += 1
    return name, i


def _is_kind(word: str) -> bool:
    return word in _KINDS or word.removesuffix("s") in _KINDS or word.endswith(_KIND_ENDINGS)


def _marks(words: list[str]) -> tuple[frozenset[int], frozenset[int]]:
    """The numbers and the months among ``words``."""
    numbers = frozenset(int(n) for w in words for n in re.findall(r"\d+", w))
    return numbers, frozenset(_MONTHS[w] for w in words if w in _MONTHS)


def _more(tokens: list[str], words: tuple[str, ...]) -> tuple[str, ...]:
    left_out = _NAME_END | _NAME_SKIP | _FILE_WORDS
    more = dict.fromkeys(w for w in tokens if _counts(w) and w not in left_out and w not in words)
    return tuple(more)[:_MAX_NAME_RUN]


def _which_file(tokens: list[str], words: tuple[str, ...], *, reading: bool) -> list[str]:
    """The words whose numbers and months say which file is meant.

    Beside the name that is a year, or, when the file is only looked for, a number with its
    own word ("flat 12"). "The 500 deposit" and "clause 12" are about what is in it, and "I
    may" and "may we" are no month.
    """
    kept = []
    for before, word, after in zip(["", *tokens], tokens, [*tokens[1:], ""]):
        if word in words or _YEAR.fullmatch(word):
            keep = True
        elif word.isdigit():
            keep = not reading and _counts(before) and before not in _NAME_END | _ABOUT
        else:
            keep = word != "may" or not {before, after} & _SUBJECTS
        if keep:
            kept.append(word)
    return kept


def _request(tokens: list[str], name: list[str], end: int, *, reading: bool) -> AskedNames | None:
    if not name:
        return None
    words = tuple(dict.fromkeys(name))
    shows_file = bool(_FILE_WORDS.intersection(tokens)) or any(map(_is_kind, words))
    numbers, months = _marks(_which_file(tokens, words, reading=reading))
    return AskedNames(words, _more(tokens[end:], words), reading, shows_file, numbers, months)


def _says(tokens: list[str], start: int) -> AskedNames | None:
    around = False
    i = _after(tokens, start, _SAYS_WITH_ARTICLE)
    if i is None:
        i = _after(tokens, start, _SAYS_BEFORE)
        if i is None:
            i = _after(tokens, start, _SAYS_AROUND)
            around = True
        if i is None or _at(tokens, i) not in _DETERMINERS:
            return None
        i += 1
    name, end = _name_at(tokens, i)
    if around and _at(tokens, end) not in _SAY_VERBS:
        return None
    return _request(tokens, name, end, reading=True)


def _where(tokens: list[str], start: int) -> AskedNames | None:
    i = _after(tokens, start, _WHERE)
    if i is None or _at(tokens, i) not in _DETERMINERS:
        return None
    name, end = _name_at(tokens, i + 1)
    found = _request(tokens, name, end, reading=False)
    # "Where is the station?" asks for no file; "where is the boiler manual?" does.
    if found and tokens[i] in _THE and not found.shows_file:
        return None
    return found


def _file_about(tokens: list[str], i: int) -> AskedNames | None:
    """``i`` is the article in "a PDF about…": the name follows the file word and "about"."""
    if _at(tokens, i + 1) not in _FILE_WORDS or _at(tokens, i + 2) not in _ABOUT:
        return None
    name, end = _name_at(tokens, i + 3)
    return _request(tokens, name, end, reading=False)


def _have(tokens: list[str], start: int) -> AskedNames | None:
    i = _after(tokens, start, _HAVE)
    if i is None or _at(tokens, i) not in _HAVE_A:
        return None
    return _file_about(tokens, i)


def _read(tokens: list[str], start: int) -> AskedNames | None:
    i = _after(tokens, start, _READ)
    if i is None:
        return None
    i = _skip(tokens, i, _READ_FILLERS)
    if _at(tokens, i) not in _DETERMINERS:
        return None
    name, end = _name_at(tokens, i + 1)
    return _request(tokens, name, end, reading=True)


def _command(tokens: list[str], start: int) -> AskedNames | None:
    i = _after(tokens, start, _COMMAND)
    if i is None:
        return None
    i = _skip(tokens, i, _COMMAND_FILLERS)
    word = _at(tokens, i)
    # "find a recipe" asks for no file; "find a PDF about…" does.
    if word in _A:
        return _file_about(tokens, i)
    if word in _THE and (found := _file_about(tokens, i)):
        return found
    name, end = _name_at(tokens, i + 1 if word in _DETERMINERS else i)
    return _request(tokens, name, end, reading=False)


def _verb_last(tokens: list[str], start: int) -> AskedNames | None:
    """German: "meinen Mietvertrag zusammenfassen"."""
    if _at(tokens, start) not in _DETERMINERS:
        return None
    name, end = _name_at(tokens, start + 1)
    verb = _at(tokens, _skip(tokens, end, _BEFORE_LAST_VERB))
    if verb not in _FIND_VERBS | _LAST_READ_VERBS:
        return None
    return _request(tokens, name, end, reading=verb in _LAST_READ_VERBS)


def _stem(name: str) -> str:
    """A file name without its extension."""
    stem, _, extension = name.rpartition(".")
    return stem if stem and extension.lower() in EXTENSIONS else name


def _stem_words(name: str) -> list[str]:
    return [w for w in split_words(_stem(name)) if _counts(w)]


def _file_name(sentence: str) -> AskedNames | None:
    """A file name written out anywhere in the sentence; it may hold spaces."""
    for match in _EXTENSION.finditer(sentence):
        head = sentence[: match.start()]
        last = re.search(r"\S*\Z", head)[0]
        written = tuple(w for w in split_words(head) if _counts(w))
        if not last or "://" in last or not written:
            continue
        rest = split_words(f"{head[: -len(last)]} {sentence[match.end() :]}")
        return AskedNames(written[-1:], _more(rest, written[-1:]), reading=True, written=written)
    return None


_SHAPES = (_says, _where, _have, _read, _command, _verb_last)


def _start(tokens: list[str]) -> int:
    """The index after the courtesy words a sentence starts with."""
    i = 0
    while _at(tokens, i) in _COURTESY or (
        _at(tokens, i) == "mir" and _at(tokens, i + 1) in _DETERMINERS | _A | {"bitte"}
    ):
        i += 1
    return i


def _reads(tokens: list[str], start: int) -> bool:
    """Whether the sentence is a command to read something."""
    last = _verb_last(tokens, start)
    return _after(tokens, start, _READ) is not None or bool(last and last.reading)


def asked_names(question: str) -> AskedNames | None:
    """What file the question asks for, or ``None``. Pure, no I/O."""
    if len(question) > MAX_QUESTION_CHARS:
        return None
    text = unicodedata.normalize("NFC", question.replace("\x00", "")).lower()
    if len(text.split()) > MAX_QUESTION_WORDS:
        return None
    sentences: list[tuple[str, list[str], int]] = []
    at = 0
    for sentence in _SENTENCE_END.split(text):
        at = text.find(sentence, at)
        tokens = split_words(sentence)
        start = _start(tokens)
        if _reads(tokens, start) and _TEXT_FOLLOWS.search(text, at):
            return None  # it is about the text that follows
        sentences.append((sentence, tokens, start))
        at += len(sentence)
    # A written file name comes first: it says exactly which file.
    for sentence, _, _ in sentences:
        if found := _file_name(sentence):
            return found
    for _, tokens, start in sentences:
        for shape in _SHAPES:
            if found := shape(tokens, start):
                return found
    return None


def _shown_name(doc: VisibleDocument) -> str:
    from services.documents import display_name_for

    return one_line_name(
        display_name_for({"display_name": doc.display_name, "file_path": doc.file_path})
    )


def _accepts(hit: NameHit, asked: AskedNames, *, with_more: bool) -> bool:
    """Whether a name ``find_by_name`` returned is the file asked for, not just a near one."""
    name = _shown_name(hit)
    stem = _stem_words(name)
    if asked.written:
        # The name's words are the words right before the extension, and no more of a name
        # stands before them ("Anna passport.pdf" is not "passport.pdf").
        before = len(asked.written) - len(stem)
        return (
            bool(stem)
            and before >= 0
            and asked.written[before:] == tuple(stem)
            and (before == 0 or asked.written[before - 1] in _BEFORE_A_FILE_NAME)
        )
    words = set(asked.words)
    own = {w for w in stem if w not in EXTRA_STOP and w not in _MONTHS and not w.isdigit()}
    # Every word asked for is in the name, or the name says nothing that was not asked for
    # and the rest is how one speaks of a document ("lease agreement" for "Lease.pdf").
    if not hit.all_words:
        if with_more or not (own and own <= words):
            return False
        if not all(_is_kind(w) or w in _ALSO_SAID for w in words - own):
            return False
    # "find my dog" is not "Dog vaccination".
    if not (asked.shows_file or own <= words):
        return False
    # "2023" is not "2024", "April" is not "March".
    camel = re.sub(r"(?<=[a-zäöüß])(?=[A-ZÄÖÜ])", " ", unicodedata.normalize("NFC", _stem(name)))
    numbers, months = _marks(re.findall(r"[^\W\d_]+|\d+", camel.lower()))
    for wanted, there in ((asked.numbers, numbers), (asked.months, months)):
        if wanted and there and not wanted & there:
            return False
    # "art" is not "Start guide"; "bill" still finds "Bills".
    word = asked.words[0]
    if len(asked.words) == 1 and len(word) in (3, 4) and word.isalpha():
        return any(w.startswith(word) and len(w) <= len(word) + 2 for w in split_words(name))
    return True


def _order(hit: NameHit, user_id: str, label: DataClass | None) -> int:
    """The person's own files, then shared ones, then what arrived by e-mail."""
    if label == DataClass.email:
        return 2
    return 0 if hit.scope == "personal" and hit.owner_user_id == user_id else 1


def _fragment(name: str, text: str) -> str:
    return f"File name: {name}\n{text}"


def _fit(name: str, text: str, question: str, *, more: bool, max_tokens: int) -> str:
    """``text`` cut so that it and its name line fit ``max_tokens``; empty: no room."""
    room = max_tokens - estimate_tokens(_fragment(name, ""))
    if room <= 0:
        return ""
    if estimate_tokens(text) > room:
        if more:
            text = beginning_and_passages(text, question, max_tokens=room)
        else:
            text = truncate_text(text, room)
    # The separator between the parts, and CJK text, can still be a little over.
    while text and (over := estimate_tokens(_fragment(name, text)) - max_tokens) > 0:
        text = text[: -4 * over]
    return text


def _withheld(fragment: str) -> bool:
    """Whether the block would leave this passage out as looking like instructions."""
    if not (config.is_injection_sanitiser_enabled() and config.get_injection_context_rescan()):
        return False
    try:
        return scan_chunk(fragment).replaced
    except Exception:  # noqa: BLE001 - the block then keeps the text and flags it
        return False


def _find(
    question: str,
    user_id: str,
    asked: AskedNames,
    *,
    max_tokens: int,
    skip_paths: Collection[str],
) -> list[AskedDocument]:
    from services.search import _caller_context

    groups = [(list(asked.words), False)]
    if asked.more and not asked.written:
        groups.insert(0, (list(asked.words + asked.more), True))
    hits: list[NameHit] = []
    for group, with_more in groups:
        rows = find_by_name(
            _caller_context(user_id), group, limit=_LOOKUP_LIMIT, readable_only=True
        )
        hits = [h for h in rows if _accepts(h, asked, with_more=with_more)]
        if hits:
            break
    hits = [h for h in hits if h.file_path not in skip_paths]
    labels = classify_paths([h.file_path for h in hits], user_id=user_id)
    hits.sort(key=lambda h: _order(h, user_id, labels.get(h.file_path)))

    wanted = MAX_DOCUMENTS if max_tokens >= _TWO_DOCUMENTS_FROM_TOKENS else 1
    texts: list[tuple[NameHit, str]] = []
    for hit in hits[:MAX_DOCUMENTS]:
        if len(texts) == wanted:
            break
        try:
            text, _ = library_text(hit, max_chars=_MAX_TEXT_CHARS)
        except Exception as exc:  # noqa: BLE001 - this document is left out
            _log.warning("asked_documents could not read a text (%s)", type(exc).__name__)
            continue
        if text and text.strip():
            texts.append((hit, text.strip()))

    # A document that drops out gives its room to the other one.
    while texts:
        second = _SECOND_DOCUMENT_TOKENS if len(texts) > 1 else 0
        found: list[AskedDocument] = []
        kept: list[tuple[NameHit, str]] = []
        for (hit, text), room in zip(texts, (max_tokens - second, second)):
            name = _shown_name(hit)
            cut = _fit(name, text, question, more=bool(asked.more), max_tokens=room)
            if cut and not _withheld(_fragment(name, cut)):
                found.append(AskedDocument(hit, name, cut, _fragment(name, cut)))
                kept.append((hit, text))
        if len(kept) == len(texts):
            return found
        texts = kept
    return []


def find_asked(
    question: str,
    user_id: str,
    *,
    max_tokens: int,
    has_attachments: bool = False,
    skip_paths: Collection[str] = (),
) -> list[AskedDocument]:
    """The documents the question asks for by name, at most two, with their text. Never raises.

    ``max_tokens`` covers each document's ``File name:`` line and text together.
    """
    try:
        asked = asked_names(question)
        # "Summarise the letter" next to an attached file means that file.
        if asked is None or (has_attachments and asked.reading):
            return []
        return _find(question, user_id, asked, max_tokens=max_tokens, skip_paths=skip_paths)
    except Exception as exc:  # noqa: BLE001 - the turn goes on without it
        _log.warning("asked_documents failed (%s)", type(exc).__name__)
        return []
