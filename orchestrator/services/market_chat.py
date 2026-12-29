# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
""" "Check prices for a drone on Marketplace", read from the member's own message (LUM-1211).

English and German word rules, no model (the style of ``services/house/list_commands.py``).
The **whole** message must be the request and it must name the site, so no text from a mail,
a document or a web page can take part. Anything else is an ordinary turn. A form that isn't
clearly about a price ("find X on eBay") is ``loose``: it is an ordinary turn until a browser
of the member has asked for work.

Linear on purpose: the message is capped and collapsed first, every verb is anchored, and the
only unbounded repetition in a pattern is the search words themselves.

The sentences about a search are here too.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from dataclasses import field

from services.house.list_commands import plain

from services import market_searches

_log = logging.getLogger(__name__)

MAX_MESSAGE_CHARS = 300
MIN_WORDS_CHARS = 2
MAX_WORDS_CHARS = 80

SITES = {"facebook": "Facebook Marketplace", "ebay": "eBay", "gumtree": "Gumtree"}


@dataclass(frozen=True)
class Request:
    site: str
    words: str
    max_price: float | None = None
    loose: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class TwoSites:
    loose: bool = field(default=False, compare=False)


_LEADING = re.compile(
    r"^(?:please|bitte|hey|lumogis|(?:can|could|would) you|kannst du)\b[ ,!:]*", re.IGNORECASE
)
_TRAILING_PLEASE = re.compile(r"(?<![ ,])[ ,]+(?:please|bitte)$", re.IGNORECASE)

# Not "facebook" alone: "find John Smith on Facebook" is about a person.
_SITE_NAME = r"(?:(?:facebook|fb) )?market ?place|ebay|gumtree"
_SITE = rf"(?:(?:the|dem|der) )?(?P<site>{_SITE_NAME})"
_A_SITE = rf"(?:(?:the|dem|der) )?(?:{_SITE_NAME})"
_TWO_SITES = re.compile(
    rf"\b{_A_SITE}(?:,| and| or| und| oder| &) (?:(?:on|auf|bei) )?{_A_SITE}\b", re.IGNORECASE
)
_OTHER_SITE = re.compile(r"\b(?:market ?place|ebay|gumtree)\b", re.IGNORECASE)

_X = r"(?P<words>.+)"
_ON = rf" on {_SITE}$"
_AUF = rf" (?:auf|bei) {_SITE}$"
_PREISE = r"(?:(?:die|den) )?preise?n? (?:für|fuer|von) "
_SUCHE = r"^(?:suche?|finde?) (?:mir )?(?:mal )?"


def _forms(*patterns: str) -> tuple[re.Pattern, ...]:
    return tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)


_PRICE_FORMS = _forms(
    r"^(?:check|look up|compare|find|get)(?: me)? (?:the )?prices? (?:of|for) " + _X + _ON,
    rf"^(?:check|look up|compare|find|get)(?: me)? (?:the )?prices? on {_SITE} (?:of|for) {_X}$",
    rf"^price ?check (?:for |on )?(?P<words>.+?)(?: (?:on|auf|bei))? {_SITE}$",
    r"^what(?:'s| is| are) the (?:(?:current|going|usual) )?prices? (?:of|for) " + _X + _ON,
    r"^what(?:'s| is| are) " + _X + r" (?:going for|worth|selling for)" + _ON,
    r"^how much (?:is|are) " + _X + r" (?:going for|worth|selling for)" + _ON,
    r"^how much (?:is|are) " + _X + _ON,
    r"^(?:what|how much) (?:does|do) " + _X + r" (?:cost|go(?:es)? for|sells? for)" + _ON,
    r"^(?:prüfe?|pruefe?|checke?|vergleiche?|suche?|schau) (?:mir )?(?:mal )?(?:nach )?"
    + _PREISE
    + _X
    + _AUF,
    r"^(?:was|wie ?viel) koste(?:t|n) " + _X + _AUF,
)
# Not clearly about a price: these could be meant for anything else Lumogis does.
_LOOSE_FORMS = _forms(
    rf"^search {_SITE} for {_X}$",
    rf"^check {_SITE} for {_X}$",
    r"^(?:search|look) for " + _X + _ON,
    r"^find (?:me )?" + _X + _ON,
    rf"{_SUCHE}(?:auf|bei) {_SITE} nach {_X}$",
    _SUCHE + r"(?:nach )?" + _X + _AUF,
)

_PRICE_WORD = (
    r" (?:for )?(?:under|below|up to|less than|unter|bis zu|bis|höchstens|hoechstens"
    r"|maximal|max\.?) "
)
_NUMBER = r"(?P<number>\d{1,9}(?:[.,]\d{3}){0,3}(?:[.,]\d{1,2})?k?)"
_BEFORE = r"(?:AU\$|A\$|\$|€|£|AUD|EUR) ?"
_AFTER = r" ?(?:\$|€|£|AUD|EUR|Euros?|dollars|bucks)"
# At the very end of the message a number is enough.
_PRICE_AT_END = re.compile(
    rf"{_PRICE_WORD}(?P<before>{_BEFORE})?{_NUMBER}(?P<after>{_AFTER})?$", re.IGNORECASE
)
_ENDS_WITH_SITE = re.compile(rf"\b(?:{_SITE_NAME})$", re.IGNORECASE)
# Inside the sentence it needs its currency: "Air Max 90" and "iPhone 15 Pro Max" are names.
_PRICE_INSIDE = tuple(
    re.compile(_PRICE_WORD + amount + "$", re.IGNORECASE)
    for amount in (rf"{_BEFORE}{_NUMBER}(?:{_AFTER})?", _NUMBER + _AFTER)
)

_ARTICLES = frozenset("a an the some ein eine einen einem einer der die das den".split())
_POINTING = frozenset("it this that them these those me my mine mir mich es das diese".split())
# Search words that start like this are a question or about the member's own things.
_NOT_A_THING = re.compile(
    r"(?:my|mein(?:e[mnrs]?|s)?|unser(?:e[mnrs]?|s)?|our|out|how|what|someone|tips|notes"
    r"|e-?mails?|they|that)\b",
    re.IGNORECASE,
)
_FEE_WORDS = re.compile(
    r"\b(?:fees?|postage|shipping|listing|geb(?:ü|ue)hr(?:en)?|versand|anzeigen?)\b",
    re.IGNORECASE,
)


def _amount(raw: str) -> float:
    """ "1,500", "1.500", "99,50" and "1.5k" as a number."""
    thousands = raw[-1] in "kK"
    digits = raw.rstrip("kK")
    decimals = re.search(r"[.,](\d{1,2})$", digits)
    whole = digits[: decimals.start()] if decimals else digits
    value = float(re.sub(r"\D", "", whole) + (f".{decimals[1]}" if decimals else ""))
    return value * 1000 if thousands else value


def _is_name(text: str, price: re.Match) -> bool:
    """ "search eBay for Nike Air Max 90": "max" and a bare number end a name, unless they
    follow the site itself."""
    bare = not price["before"] and not price["after"]
    word = price[0].split()[-2].lower().rstrip(".")
    before = text[: price.start()].rstrip(" ,")
    return bare and word == "max" and not _ENDS_WITH_SITE.search(before)


def parse(message: str) -> Request | TwoSites | None:
    """The request the whole message is, or ``None`` for an ordinary turn."""
    if len(message) > MAX_MESSAGE_CHARS:
        return None
    text = " ".join(message.replace("’", "'").split())
    while found := _LEADING.match(text):
        text = text[found.end() :]
    text = _TRAILING_PLEASE.sub("", text.rstrip(" .!?")).rstrip(" .!?,")

    price = None
    if (found := _PRICE_AT_END.search(text)) and not _is_name(text, found):
        price, text = _amount(found["number"]), text[: found.start()].rstrip(" ,")
    text, two = _TWO_SITES.subn("ebay", text)
    loose = False
    found = next((m for m in (form.match(text) for form in _PRICE_FORMS) if m), None)
    if found is None:
        loose = True
        found = next((m for m in (form.match(text) for form in _LOOSE_FORMS) if m), None)
    if found is None:
        return None

    words = found["words"].rstrip(" ,")
    for pattern in _PRICE_INSIDE:
        if inside := pattern.search(words):
            price = _amount(inside["number"]) if price is None else price
            words = words[: inside.start()].rstrip(" ,")
            break
    first, _, rest = words.partition(" ")
    if rest and first.lower() in _ARTICLES:
        words, first = rest, rest.partition(" ")[0]
    if (
        not MIN_WORDS_CHARS <= len(words) <= MAX_WORDS_CHARS
        or not any(c.isalnum() for c in words)
        or words.lower() in _POINTING
        or _NOT_A_THING.match(words)
        or _FEE_WORDS.search(words)
        or _OTHER_SITE.search(words)
        or (price is not None and not 0 < price < 1e10)
    ):
        return None
    if two:
        return TwoSites(loose)
    name = found["site"].lower()
    site = "facebook" if "market" in name else name
    return Request(site, words, price, loose)


# -- what Core answers ----------------------------------------------------------------------

ONE_SITE = "I can check one site at a time. Which one first?"
NEEDS_SAVED_CHAT = (
    "I can only do this in a saved chat, because the answer comes a few minutes later."
)
NOT_ANSWERING = (
    "The browser on your computer isn't answering. Chrome or Edge has to be open and the "
    "computer awake. Then ask me again."
)
LOCAL_ONLY = (
    "Your privacy level is Local only, so nothing you ask here goes to a website. You can still "
    "search in the Lumogis panel of your browser. To ask from chat, choose Local AI + online "
    "lookups in Settings, under Privacy. If you can't choose it, an admin has set the level for "
    "the household."
)
NOT_CONNECTED = (
    "To do this I need the browser on your computer. Connect it in Settings, under Lumogis in "
    "your browser, and switch on Start searches from chat in its panel. If you have done that "
    "already, open Chrome or Edge on that computer and ask me again in a minute."
)
JUST_STOPPING = "The last search is just stopping. Ask me again in a moment."
WENT_WRONG = "Something went wrong, so nothing was started. Try again."
MOVED = "This search goes on in a newer message."
SILENT = "The browser stopped answering during the search. Is the computer still awake?"
STOPPED_BEFORE = "Stopped before it started."


# What a chat would turn into a link by itself: a zero width space put there stops it.
AUTOLINK = re.compile(r"(?i)(?<=www)(?=\.)|(?<=:)(?=//)|(?=@)")


def shown(text: str) -> str:
    """Somebody's words as the chat shows them: no Markdown, and no coded characters."""
    return plain(text).replace("&", "\\&")


def asking(request: Request) -> str:
    return (
        f'I\'m asking the browser on your computer to check prices for "{shown(request.words)}" '
        f"on {SITES[request.site]}. This takes a few minutes, and the answer will appear here."
    )


def not_allowed(site: str) -> str:
    return (
        f"Your browser isn't allowed to search {SITES[site]} yet. Search there once in the "
        "Lumogis panel on your computer, then ask me again."
    )


def never_started(site: str) -> str:
    return (
        "No browser started this search. On your computer, Chrome or Edge has to be open and "
        "awake, with Start searches from chat switched on in the Lumogis panel and "
        f"{SITES[site]} searched there once before."
    )


def _still_checking(search: dict) -> str:
    where = SITES[search["site"]]
    if not search["same_chat"] and search["title"]:
        where += f' in the chat "{shown(search["title"])}"'
    return (
        f'I\'m still checking prices for "{shown(search["words"])}" on {where}. '
        "Stop that one first, or wait for its answer."
    )


def _same(search: dict, request: Request) -> bool:
    price = None if search["max_price"] is None else float(search["max_price"])
    wanted = None if request.max_price is None else round(request.max_price, 2)
    return (search["site"], search["words"].casefold(), price) == (
        request.site,
        request.words.casefold(),
        wanted,
    )


def _start(user_id: str, request: Request, answer_id: str) -> str:
    market_searches.settle(user_id)
    search = market_searches.active(user_id, answer_id)
    if search is not None and not search["stop_wanted"] and _same(search, request):
        old = str(search["message_id"])
        if market_searches.move(user_id, str(search["id"]), old, answer_id, MOVED):
            return asking(request)
        search = None  # it ended just now
    elif search is not None and search["same_chat"]:
        if not market_searches.on_shown_path(user_id, search, answer_id):
            # Its question was edited away: nobody would see its answer.
            market_searches.stop(user_id, str(search["id"]))
            search = market_searches.active(user_id, answer_id)
    if search is None:
        args = (request.site, request.words, request.max_price)
        if market_searches.create(user_id, answer_id, *args):
            return asking(request)
        search = market_searches.active(user_id, answer_id)  # another device was first
    if search is None:
        return WENT_WRONG
    return JUST_STOPPING if search["stop_wanted"] else _still_checking(search)


@dataclass(frozen=True)
class Reply:
    """Core's answer. With a ``request`` the text is known once the answer has its id."""

    user_id: str
    text: str = WENT_WRONG
    request: Request | None = None

    def begin(self, answer_id: str) -> str:
        """Start the search for this answer, or move the running one to it. Never raises."""
        if self.request is None:
            return self.text
        try:
            return _start(self.user_id, self.request, answer_id)
        except Exception as exc:  # noqa: BLE001 - never the message's words in the log
            _log.warning("market_chat: no search was started (%s)", type(exc).__name__)
            return WENT_WRONG


def answer(
    user_id: str, text: str, *, saved: bool, web_search: bool, has_files: bool
) -> Reply | None:
    """Core's answer to a price check, or ``None`` for any turn it doesn't own."""
    request = None if has_files else parse(text)
    if request is None:
        return None
    browser = market_searches.presence(user_id)
    if browser is None and request.loose:
        return None
    if not saved:
        return Reply(user_id, NEEDS_SAVED_CHAT)
    if isinstance(request, TwoSites):
        return Reply(user_id, ONE_SITE)
    if browser is None and web_search:
        return None  # a member who only uses web search keeps it
    if not market_searches.lookups_allowed(user_id):
        return Reply(user_id, LOCAL_ONLY)
    if browser is None:
        return Reply(user_id, NOT_CONNECTED)
    fresh, sites = browser
    if not fresh:
        return Reply(user_id, NOT_ANSWERING)
    if request.site not in sites:
        return Reply(user_id, not_allowed(request.site))
    return Reply(user_id, request=request)
