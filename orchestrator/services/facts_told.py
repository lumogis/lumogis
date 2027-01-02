# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
""" "Remember that ..." read from the member's typed message, English and German (LUM-1222).

Pure: no model takes part, and the fact is kept in the member's own words. A question, a
task ("remember to ...") or a request to recall is not a fact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_MESSAGE_CHARS = 500
MAX_FACT_CHARS = 300
_READ_CHARS = 2000
# What may stand before "remember that" as a clause of its own.
_LEAD_CHARS = 120


@dataclass(frozen=True)
class Told:
    fact: str
    #: What else the message asks; the whole message then also goes to the model.
    rest: str | None = None


# What may stand before the request without changing it: "oh and", "fyi", "from now on".
_LEAD_IN = (
    r"(?:(?:please|pls|plz|kindly|before that|first|be so kind as to|i need you to|"
    r"just so you|something to|für die zukunft|zur info|"
    r"kleine info zum|danke dir|note to|(?:can|could|would|will) (?:you|u)|you should|"
    r"i['’]?d like you to|"
    r"i want you to|would you mind|(?:one more|another) thing to|note for you to|"
    r"bitte|kannst du|könntest du|würdest du|(?:können|könnten|würden) sie|du sollst|"
    r"sei(?:en sie)? so (?:nett|lieb|gut) und|"
    r"ich (?:möchte|will|hätte gern),? dass|ja|na|gut|"
    r"thanks|thank you|danke(?: dir)?|ok|okay|"
    r"oh|hey|hi|hallo|ach|so|also|and|und|but|aber|fyi|btw|by the way|just|übrigens|noch was|"
    r"from now on|ab jetzt|für später|note to self(?: and to you)?|"
    r"lumogis)\b[\s,:.!-]*)*"
)
_REMEMBER = (
    r"(?:r[em]{1,5}ber(?:ing)?|renember|commit to memory|keep in mind|bear in mind|"
    r"(?:don['’]?t|do not) forget|"
    r"memori[sz]e|make a mental note|note for (?:the )?future|for (?:future|your) reference|"
    r"(?:add|save|store|put)(?: this| it)? (?:to|in) (?:your|the) memory)"
)
_FILLER = (
    r"(?:[\s,]*(?:please|pls|plz|going forward|for later|for (?:the )?future|for next time|"
    r"about me|for me|from now on|always)\b)*"
)
_REMEMBER_DE = (
    r"(?:me?rke?(?: es)? d(?:ir|ri)|merken sie sich|merkst du dir|du dir(?: bitte)? merkst|"
    r"sie sich(?: bitte)? merken|bitte (?:dauerhaft |immer |gut )?merken|(?:dir|"
    r"sich)(?: bitte)? merken|"
    r"denke? (?:bitte )?(?:daran|dran)|behalte?|vergiss (?:bitte )?nicht|"
    r"speichere?(?: es| das)?(?: dir)?|dir (?:bitte )?(?:notieren|aufschreiben)|"
    r"notiere? dir in deinem gedächtnis)"
)
_FILLER_DE = (
    r"(?:[\s,]*(?:bitte|noch|doch|mal|auch|ab|nebenbei|für \w+ (?:nächste mal|anfragen)|"
    r"fürs nächste mal|für später|für die zukunft|im (?:kopf|hinterkopf)|"
    r"in deinem gedächtnis)\b)*"
)

_ENGLISH = re.compile(
    rf"^{_LEAD_IN}{_REMEMBER}{_FILLER}"
    r"(?:\s+(?:this|it)\b)?(?:\s+that\b\s*[:,]?|\s*(?P<colon>:))\s*(?P<fact>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_GERMAN = re.compile(
    rf"^{_LEAD_IN}{_REMEMBER_DE}(?:\s+das\b(?=\s*(?::|,|bitte)))?{_FILLER_DE}"
    r"(?:\s*,?\s*(?:dass|daß|das(?=\s+(?:ich|wir|er|sie|es|der|die|mein|unser)\w*\s+\w+\s+\w+))\b|"
    r"\s*(?P<colon>:))\s*(?P<fact>.+)$",
    re.IGNORECASE | re.DOTALL,
)
# Without "that": what follows must be a statement of its own.
_BARE = re.compile(
    rf"^{_LEAD_IN}{_REMEMBER}(?:\s+(?:this|it)\b)?{_FILLER}\s*[\s,.:]\s*(?P<fact>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_BARE_DE = re.compile(
    rf"^{_LEAD_IN}{_REMEMBER_DE}{_FILLER_DE}\s*[\s,]\s*(?P<fact>.+)$", re.IGNORECASE | re.DOTALL
)
_STATEMENT_DE = re.compile(
    r"^(?!(?:wie|was|wann|wo|wer|warum|welche\w*)\b)"
    r"(?:(?:ich|wir|er|sie)|(?:mein|unser|der|die|das)\w*\s+[\w-]+|(?-i:[A-ZÄÖÜ])[\w-]+)"
    r"\s+[\w-]+\s+\w.*$",
    re.IGNORECASE | re.DOTALL,
)
# "remember we talked about ..." recalls something, it states nothing.
_RECALLED = (
    r"(?!\w+(?:['’]\w+)?\s+(?:\w+ly\s+)?(?:told|talked|said|asked|discussed|spoke|mentioned|showed|"
    r"sent|wrote|gave|were (?:talking|discussing)|was (?:telling|asking|saying))\b)"
)
_STATEMENT = re.compile(
    rf"^{_RECALLED}(?:"
    r"(?:i['’]?m|i['’]?ve|we['’]re|we['’]ve|he['’]s|she['’]s|they['’]re|it['’]s)\b.+"
    r"|(?:i|we|he|she|they)\s+\w+.+"
    r"|(?:(?:my|our|his|her|their|the|a)\s+)?[\w'’-]+(?:\s+[\w'’-]+){0,4}?\s+"
    r"(?:is|are|was|has|have|had|can['’]?t|cannot|can|doesn['’]?t|don['’]?t|does|likes?|loves?|"
    r"hates?|prefers?|needs?|wants?|works?|lives?|goes|gets|takes|starts?|eats?|wears?)\b.+"
    r"|(?:my|our|the)\s+(?:[\w-]+\s+){1,3}\w{2,}s\s+(?:at|on|in|from|by|to|with|off|"
    r"under|only|never|"
    r"every|no)\b.+)$",
    re.IGNORECASE | re.DOTALL,
)
_COMMA_REQUEST = re.compile(
    r"(?:\s*[,;]|\s+[-–]|\s+so)\s+(?=(?:so |also |then |dann |please |bitte )*"
    r"(?:remind (?:me|us)|erinner[ne]? (?:mich|uns)|tell (?:me|us)|sag (?:mir|uns|das)|"
    r"look up|i want you to|i['’]?d like you to|(?:can|could) you|kannst du|könntest du|"
    r"(?:plan|give|show|suggest|recommend|adapt|write|make|find|compare|draft|explain|improve|"
    r"check|text|ask|turn|mute|order|book|call|put|add|set)\s+"
    r"(?:me|us|an?|the|this|that|these|some|it|him|her|them|two|my|our)|"
    r"(?:plane?|vergleiche?|schreibe?|empfiehl|zeige?|suche?|mache?|gib|erkläre?|passe?|"
    r"stelle?|bestelle?|frage?|trage?|drehe?|packe?|setze?|füge?)\s+"
    r"(?:mir|uns|ihn|sie|es|ein\w*|das|den|die|diese\w*|mit))\b)",
    re.IGNORECASE,
)
# "that book we talked about": a thing recalled, nothing stated.
_THING_RECALLED = re.compile(
    r"^(?:[\w'’-]+\s+){1,3}(?<!and )(?<!und )(?:we|i|you)\s+(?:talked|discussed|liked|saw|had|"
    r"found|went|bought|read|watched|tried|mentioned|told|said|spoke|were|visited|looked)\b",
    re.IGNORECASE,
)
# A letter's opening or a quotation: what follows is not the member speaking.
_NOT_THE_MEMBER = re.compile(
    r"(?<!^)\b(?:dear|hi|hello|hallo|liebe[rs]?|sehr geehrte\w*)\b\s+\w+|[\"“„”]|:\s*$",
    re.IGNORECASE,
)
# A request to work on a text: what follows may be that text.
_TEXT_WORK = re.compile(
    r"\b(?:translate|summari[sz]e|rewrite|proofread|reply|übersetz\w*|fass\w*|korrigier\w*|"
    r"email|e-mail|mail|letter|brief|message|nachricht|poem|gedicht|story|geschichte)\b",
    re.IGNORECASE,
)
_AT_THE_END = re.compile(
    r"^(?P<fact>.+?)(?P<break>\s*[.!;,\n]\s*|\s+)(?:(?:and|so|und|also)\s+)?"
    r"(?:(?:please|pls|plz|can you|could you)\s+)*"
    rf"(?:{_REMEMBER}(?: (?:that|this|it))?|keep (?:that|this|it) in mind|"
    r"(?:bitte\s+)?me?rke? dir das|merkst du dir das|bitte merken|vergiss das (?:bitte )?nicht)"
    r"(?:\s+for me|\s+für mich)?(?:\s*,?\s*(?:please|pls|thanks|thank you|ok|okay|bitte|danke))*"
    r"(?:(?:\s*[,.!?]\s+(?:(?:and|und)\s+)?|\s+(?:and|und)\s+)(?P<rest>.+)|\s*[.!?]*)$",
    re.IGNORECASE | re.DOTALL,
)
_SAYS_THAT = re.compile(r"\b(?:that|this|it|das|bitte merken)\b", re.IGNORECASE)
_POLITE_QUESTION = re.compile(
    r"^\W*(?:please |bitte )?(?:(?:can|could|would|will|kannst|könntest|würdest) (?:you|u|du)|"
    r"(?:können|könnten|würden) sie)\b",
    re.IGNORECASE,
)
_CLAUSE_START = re.compile(r"(?<=[.!?,;])\s+|\s+(?=(?:and|und)\s)|\s+[-–]\s+|\n+")

# "2. Februar", "3. Klasse" and "Dr. Okafor" are no ends of a sentence.
_SENTENCE_BREAK = re.compile(
    r"(?<=[.!?])(?<!\bDr\.)(?<!\bMr\.)(?<!\bMrs\.)"
    r"(?!(?<=\d\.)\s+(?:jan|feb|mär|apr|mai|jun|jul|aug|sep|okt|nov|dez|klasse|stock|woche))"
    r"\s+|\n+",
    re.IGNORECASE,
)
# A further sentence that begins like this asks for something.
_REQUEST = re.compile(
    r"^(?:translate|summari[sz]e|rewrite|übersetz\w*|please|can|could|would|will|whats?|"
    r"how|why|when|where|who|which|give|tell|show|make|"
    r"write|find|list|put|set|remind|add|suggest|help|draft|explain|was|wie|wann|wo|wer|warum|"
    r"welche[rsnm]?|gib|sag|zeig|mach|schreib|such|setz|erinner\w*|füg|hilf|erklär\w*|kannst|"
    r"könntest|bitte|then)\b",
    re.IGNORECASE,
)
_LEAD = re.compile(
    r"^(?:(?:and|now|then|also|ok|okay|so(?! wie\b)|und|jetzt|dann|nun)\b[\s,:]*)+", re.IGNORECASE
)
# "Adapt this recipe.", "Pass das Rezept an.": any other word, straight before what it is
# done to. Prepositions, articles and the like begin statements, and so do "Fridays", "abends".
_DO_THIS = re.compile(
    r"^(?!(?:on|in|at|for|with|from|by|to|of|about|after|before|during|since|until|like|unlike|"
    r"not|no|is|are|if|when|because|as|than|or|both|all|half|only|even|just|maybe|that|this|it|"
    r"there|here|the|an?|but|without|behind|above|below|near|next|inside|outside|every|each|against|around|over|under|between|plus|except|"
    r"für|auf|im|am?|an|mit|bei|nach|vor|seit|oder|aber|auch|nur|alle|beide|um|gegen|ohne|von|"
    r"zu|über|unter|durch|dass|weil|wenn|als|ist|sind|hat|haben|mag|isst|der|die|das|den|dem|"
    r"eine?|wegen|laut|sonst|heute|morgen|immer|nie|manchmal|deshalb|außer|zwischen|hinter|neben|jede[nrs]?)\b)"
    r"(?!\w*[^s\W]s\s)(?!\w*ss?t\s)[^\W\d_]+\s+"
    r"(?:me|us|an?|the|this|that|these|those|some|something|it|"
    r"mir|uns|ein|eine[nmrs]?|das|den|die|dem|diese[nmrs]?|etwas|mal|bitte)\b",
    re.IGNORECASE,
)
# "Plan meals for the week.": here only the word itself tells, so a statement goes first.
_DO = re.compile(
    r"^(?:plan|recommend|adapt|compare|improve|check|look|search|book|order|create|prepare|"
    r"ask|text|turn|mute|call|stell|bestell|frag|trag|dreh|pack|"
    r"calculate|convert|turn|shorten|pick|choose|read|start|fix|correct|organi[sz]e|describe|"
    r"rate|sort|change|let['’]?s|"
    r"plane?|empfiehl|empfehle|vergleiche?|passe?|nenne?|berechne|erstelle?|prüfe?|lies|rechne|"
    r"mache|koche?|schlage?|formuliere?|verbessere?|bereite|ordne|sortiere?|finde)\b",
    re.IGNORECASE,
)
_WANTED = re.compile(
    r"^(?:i|we)(?: need|['’]?d like| want| would like)\b.*\b(?:ideas?|recipes?|suggestions?|"
    r"tips?|plan|list|help)\b|"
    r"^(?:ich|wir) (?:brauche?n?|suchen?|möchten?|hätten? gern\w*)\b.*(?:rezepte?|ideen?|"
    r"vorschl\w*|tipps?|hilfe|liste|plan)\b",
    re.IGNORECASE,
)
# "When we make pesto, make it without nuts": what follows the comma belongs to the fact.
_CONDITION = re.compile(
    r"^(?:dass\s+)?(?:when|whenever|if|wenn|falls|sobald|immer wenn)\b", re.IGNORECASE
)
# "..., und sag mir ..." inside the same sentence.
_AND_REQUEST = re.compile(
    r"\s*,?\s+(?:and|und)\s+(?=(?:then |dann )?(?:please|bitte|tell me|give me|show me|explain|"
    r"suggest|(?:can|could) you|kannst du|könntest du|"
    r"look up|trag (?:es|das|ihn|sie)|what|which|how|remind (?:me|us)|"
    r"set (?:a|an|me)|put (?:it|this|that) (?:in|on)|"
    r"help me|write (?:me|a|an)|draft|schreibe? mir|mach mir|hilf mir|nenn mir|mir (?=.*en[?.]?$)|"
    r"add (?:it|this|that) to|erinner[ne]? (?:mich|uns)|"
    r"sag|gib|zeig|erklär|such|schlag|empfiehl|was|wie|welche[rsnm]?)\b"
    r"(?!\s+(?:gut|gern)))",
    re.IGNORECASE,
)
_SO_REQUEST = re.compile(
    r"\s*,?\s+so\s+(?=(?:please|suggest|recommend|give me|tell me|show me|find me|"
    r"(?:can|could) you|(?:what|how|which|where) (?:should|can|could|do|would|is|are))\b)",
    re.IGNORECASE,
)
# "Remember: buy milk" and "vergiss nicht: Milch kaufen" are tasks, not facts.
_TASK = re.compile(
    r"^(?:(?:buy|call|ring|get|take|send|pay|book|pick|bring|clean|water|email|text|return|"
    r"renew|cancel|check|collect|order|wash|feed|go|do|make|finish|submit)\b.*|"
    r"(?!.*\b(?:ist|sind|hat|haben|mag|mögen|wir|ich|er|sie|es)\b).*\b[a-zäöüß]+(?:en|ern|eln))"
    r"[.!]*$",
    re.IGNORECASE | re.DOTALL,
)
# "I can't remember that", "do you remember that": the words before belong to the verb.
_ENDS_OPEN = re.compile(
    r"\b(?:i|we|you|they|he|she|to|not|can|can['’]?t|cannot|don['’]?t|didn['’]?t|always|never|will|"
    r"still|who|must|should)$",
    re.IGNORECASE,
)
_NOT_A_FACT = re.compile(r"^(?:to|time|when|how|the time)\b", re.IGNORECASE)

_MENTION = re.compile(
    rf"\b(?:{_REMEMBER}|{_REMEMBER_DE}|keep (?:that|this|it) in mind|bitte merken)\b",
    re.IGNORECASE,
)
# Asking what was said, or a task: no reason to talk about saving.
_ONLY_RECALL = re.compile(
    r"\b(?:do|did|can|don['’]?t) you remember\b|\bi (?:can['’]?t|cannot|don['’]?t) remember\b|"
    r"\bremember (?:to|when|how|the time)\b",
    re.IGNORECASE,
)


def _is_task(fact: str) -> bool:
    return bool(_TASK.match(fact)) and not _STATEMENT.match(fact)


_ONLY_ASKED_AGAIN = re.compile(
    rf"(?:(?:please|bitte)\s+)?(?:{_REMEMBER} (?:that|this|it)|merke? dir das)(?: bitte)?[.!]*",
    re.IGNORECASE,
)


# "25 min. when the bridge is shut", "um ca. 7 Uhr": no end of a sentence before a small
# letter or a number.
_SHORT_FORM = re.compile(
    r"\b(?:min|max|approx|ca|st|no|nr|str|prof|mon|tues?|wed|thurs?|fri|sat|sun|hrs?|std|"
    r"[a-z]\.\s?[a-z])\.$",
    re.IGNORECASE,
)


def _sentence_breaks(text: str) -> list[re.Match[str]]:
    return [
        b
        for b in _SENTENCE_BREAK.finditer(text)
        if text[b.end() : b.end() + 1].isupper()
        or not _SHORT_FORM.search(text[max(0, b.start() - 12) : b.start()])
    ]


def _asks(sentence: str) -> bool:
    """A further sentence that wants something. In doubt it states something: a request kept
    with a fact is seen on the facts page, a fact that is dropped is not."""
    if sentence.endswith("?"):
        return True
    said = _LEAD.sub("", sentence)
    if _REQUEST.match(said) or _DO_THIS.match(said) or _WANTED.match(said):
        return True
    return bool(_DO.match(said)) and not _STATEMENT.match(said)


def _request_inside(sentence: str) -> re.Match[str] | None:
    """Where "..., and tell me ..." starts inside a sentence."""
    patterns = [_AND_REQUEST, _SO_REQUEST]
    if not _CONDITION.match(sentence):
        patterns.append(_COMMA_REQUEST)
    found = (p.search(sentence) for p in patterns)
    return min((m for m in found if m and m.start()), key=lambda m: m.start(), default=None)


def _split(text: str) -> tuple[str, str | None]:
    """``(fact, rest)``: the rest starts at the first further sentence, or "and ..." clause,
    that is a question or a request."""
    start = kept = 0
    for brk in [*_sentence_breaks(text), None]:
        end = brk.start() if brk else len(text)
        sentence = text[start:end].strip()
        if start and brk is None and _ONLY_ASKED_AGAIN.fullmatch(sentence):
            return text[:kept].strip(), None
        if start and _asks(sentence):
            return text[:kept].strip(), text[start:].strip()
        inside = _request_inside(text[start:end])
        if inside is not None:
            return text[: start + inside.start()].strip(), text[start + inside.end() :].strip()
        if brk is not None:
            kept, start = end, brk.end()
    return text.strip(), None


def _tidy(fact: str) -> str:
    """One line, a capital first letter and an end mark, otherwise as typed."""
    fact = re.sub(r"\s*[:;]-?[)(D]$", "", " ".join(fact.split())).rstrip(" ,;:")
    if not fact:
        return ""
    first = fact.split(" ", 1)[0]
    if first.islower() or first.lower() in ("i'm", "i’m", "i've", "i’ve"):
        fact = fact[0].upper() + fact[1:]
    return fact if fact.endswith((".", "!", "?", "…")) else fact + "."


_GOES_ON = re.compile(r"(?:and|und|please|pls|bitte|thanks|danke|ok|okay)\b", re.IGNORECASE)


def _made(fact: str, rest: str | None, prefix: str = "", *, said_that: bool = False) -> Told | None:
    fact = fact.strip()
    # "... remember that? Any tips": the words after it are no fact.
    if (
        len(fact.split()) < 2
        or not fact[0].isalnum()
        or _GOES_ON.match(fact)
        or fact.endswith("?")
        or "\n" in fact
    ):
        return None
    # "remember when ..." recalls; "remember that when I ask ..." states.
    if _NOT_A_FACT.match(fact) and not (said_that and fact[:4].lower() == "when"):
        return None
    tidy = _tidy(prefix + fact)
    if not re.search(r"\w", fact):
        return None
    return Told(tidy, rest)


def _asked_politely(text: str) -> str:
    """ "Can you remember that I work nights? ..." without the question mark that belongs to
    the request, when what follows is a statement."""
    if not _POLITE_QUESTION.match(text):
        return text
    first = _SENTENCE_BREAK.split(text, maxsplit=1)[0]
    if not first.endswith("?"):
        return text
    english = _ENGLISH.match(first) or _BARE.match(first)
    if (
        _GERMAN.match(first)
        or _BARE_DE.match(first)
        or (english is not None and _STATEMENT.match(english["fact"]))
    ):
        return first.rstrip("? ") + "." + text[len(first) :]
    return text


def _at_the_start(text: str) -> Told | None:
    """The fact of a message, or part of one, that begins with the request."""
    text = _asked_politely(text)
    german = _GERMAN.match(text)
    if german is not None:
        fact, rest = _split(german["fact"])
        if german["colon"] and _is_task(fact):
            return None
        return _made(fact, rest, "" if german["colon"] else "Dass ")
    bare_de = _BARE_DE.match(text)
    if bare_de is not None:
        fact, rest = _split(bare_de["fact"])
        if _STATEMENT_DE.match(fact) and not _is_task(fact):
            return _made(fact, rest)
    english = _ENGLISH.match(text)
    if english is not None:
        fact, rest = _split(english["fact"])
        if english["colon"] and _is_task(fact):
            return None
        return None if _THING_RECALLED.match(fact) else _made(fact, rest, said_that=True)
    bare = _BARE.match(text)
    if bare is not None:
        fact, rest = _split(bare["fact"])
        if _STATEMENT.match(_SENTENCE_BREAK.split(fact, maxsplit=1)[0]):
            return _made(fact, rest)
    return None


def find(message: str) -> Told | None:
    """The fact the message asks to have remembered, whatever its length."""
    # Runs of blanks first: the patterns below would try every way to split them.
    text = re.sub(r"[^\S\n]+", " ", (message or "")[: 4 * _READ_CHARS])
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    if len(text) > _READ_CHARS:  # a letter or an essay, not a fact
        return _at_the_start(text[:_READ_CHARS])
    told = _at_the_start(text)
    if told is not None:
        return told
    at_the_end = _AT_THE_END.match(text)
    if at_the_end is not None:
        fact = at_the_end["fact"].strip()
        if _is_task(fact):
            return None
        rest = at_the_end["rest"]
        if (
            not _split(fact)[1]
            and not _REQUEST.match(fact)
            and not _ENDS_OPEN.search(fact)
            and not _NOT_THE_MEMBER.search(fact)
            and not _TEXT_WORK.match(fact)
            and (rest is None or rest.endswith("?") or _REQUEST.match(rest))
            # "... to remember" without "that" ends many other sentences.
            and (
                _SAYS_THAT.search(text[at_the_end.end("fact") : at_the_end.start("rest")])
                if rest is not None
                else _SAYS_THAT.search(text[at_the_end.end("fact") :])
                or _STATEMENT.match(fact)
                or _STATEMENT_DE.match(fact)
            )
        ):
            return _made(fact, rest)
    # The request after another clause: "my size changed, remember that ...". A question or a
    # request before it is the rest; one that leads into it ("Write a poem: ...") takes it over.
    for start in _CLAUSE_START.finditer(text):
        before, after = text[: start.start()].strip(), text[start.end() :]
        if len(before) > _LEAD_CHARS or "\n" in text or _NOT_THE_MEMBER.search(before):
            return None  # a letter or another text, perhaps pasted
        told = _at_the_start(after)
        if told is None:
            continue
        asks = before.endswith("?") or _REQUEST.match(before) is not None
        joined = re.match(r"(?:and|und)\b", after, re.IGNORECASE)
        if _TEXT_WORK.search(before) and not joined:
            return None
        if asks and not joined and not before.endswith((".", "!", "?")):
            return None
        return Told(told.fact, told.rest or (before if asks else None))
    return None


def too_long(message: str, told: Told) -> bool:
    long_message = told.rest is None and len(message.strip()) > MAX_MESSAGE_CHARS
    return long_message or len(told.fact) > MAX_FACT_CHARS


def read(message: str) -> Told | None:
    """:func:`find`, or ``None`` when the message or the fact is too long to save."""
    told = find(message)
    if told is None or too_long(message, told):
        return None
    return told


def mentions_remembering(message: str) -> bool:
    """The message talks about remembering, so the model must not claim to have saved."""
    return bool(_MENTION.search(message or "")) and not _ONLY_RECALL.search(message or "")
