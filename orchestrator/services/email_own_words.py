# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Labels and rules said in the user's own words. :func:`read` turns one sentence into what
the page shows for checking; :func:`save` stores what the user then approved.

The on-box model only points at words the user wrote: up to three small questions per
sentence, and an answer that isn't in the sentence is dropped. Only the user's own text
goes to the model, never the text of a mail; senders are just looked up by name.

Measured with ``benchmarks/email_words_bank.py``: change a question only with a new run.
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
import time
from types import SimpleNamespace

from fastapi import HTTPException

import config
from services import email_classifier
from services import email_moves
from services import email_taxonomy
from services import local_llm_task

_log = logging.getLogger(__name__)

_DEADLINE_SECONDS = 30.0  # for all questions of one sentence
_ANSWER_TOKENS = 40
_MAX_PICKS = 8
_MAX_SAVED = 40  # labels, and rules

_PLACES = (
    "A person says how their email should be sorted. Which folder names do they want mail "
    "to go into?\nAnswer with the names only, exactly as in the sentence, separated by "
    "commas. Answer NONE if the sentence names no folder.",
    (
        ("Mail from the vet goes into Dog.", "Dog"),
        ("I want folders for Cooking, Old cars and Church.", "Cooking, Old cars, Church"),
        ("Good morning, please tidy up.", "NONE"),
        ("Alles von meinem Onkel Karl gehört zu Familie.", "Familie"),
        ("Mail from Lidl is Groceries, mail from the choir is Singing.", "Groceries, Singing"),
        ("Wenn im Betreff Einladung steht, dann in Feste.", "Feste"),
        ("Mails vom Chor in ein Label Musik am Abend.", "Musik am Abend"),
        ("Make a folder called Old friends in People.", "Old friends"),
    ),
)
_SENDERS = (
    "A person says how their email should be sorted. Who sends the mail that goes into the "
    "folder?\nAnswer with the sender only, exactly as in the sentence, separated by commas. "
    "Answer NONE if the sentence names no person, company or organisation as the sender.",
    (
        ("Mail from the vet and the pet shop goes into Dog.\nFolder: Dog", "the vet, the pet shop"),
        ("Everything about cooking goes into Recipes.\nFolder: Recipes", "NONE"),
        (
            "Lidl offers belong in Groceries, the choir's mail in Singing.\nFolder: Singing",
            "the choir",
        ),
        ("Alles von meinem Onkel Karl gehört zu Familie.\nFolder: Familie", "Onkel Karl"),
        ("Wenn im Betreff Einladung steht, dann in Feste.\nFolder: Feste", "NONE"),
        ("Rechnungen vom Gärtner kommen in Garten.\nFolder: Garten", "Gärtner"),
    ),
)
_WORDS = (
    "A person says how their email should be sorted. Which words must be in the subject or "
    "text of the mail?\nAnswer with the words only, exactly as in the sentence, separated by "
    "commas.",
    (
        ("If the subject says party or invitation, put it in Fun.", "party, invitation"),
        ("Wenn im Betreff Einladung steht, dann in Feste.", "Einladung"),
        ("Mail with the word yoga goes to Sport.", "yoga"),
    ),
)
_CATEGORY = """Email is sorted into four categories.
People: private messages from family and friends.
Admin: anything with an organisation about the person's own affairs, such as house, car, health, school, work, taxes, travel, clubs.
Updates: automatic notices, such as parcels, orders, accounts, news.
Offers: advertising, discounts.
Which category does the label belong in? Answer with one word."""  # noqa: E501
_CATEGORY_WORDS = {
    "people": "family_personal",
    "admin": "admin",
    "updates": "updates",
    "offers": "promotional_bulk",
}
# German names of the built-in ones.
_GERMAN = {
    "schule": "school",
    "versicherung": "insurance_renewal",
    "rechnungen": "bills_finance",
    "personen": "family_personal",
    "privat": "family_personal",
    "verwaltung": "admin",
    "neuigkeiten": "updates",
    "werbung": "promotional_bulk",
    "angebote": "promotional_bulk",
}

_SAYS_WORDS = re.compile(
    r"\b(subject|word|words|contains?|says|betreff|wort|wörter|enthält|steht)\b", re.I
)
_FROM = re.compile(r"\b(from|von|vom)\b", re.I)
_EXCEPTION = re.compile(r"\b(except|but not|außer|ausser|nicht)\b", re.I)
_ADDRESS = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|de|org|net|io|eu|au|uk|at|ch|co|nz|ca|us|info)\b",
    re.I,
)
_ARTICLE = re.compile(
    r"^(the|our|my|from|von|vom|der|die|das|dem|den|meiner|meinem|meine|unser|unsere|sister|mum|"
    r"schwester|bruder)\s+",
    re.I,
)
_PRONOUNS = ("ich", "i", "we", "wir")
# A place follows one of these, rather than being part of who sends it.
_ARTICLES = r"(?:(?:the|a|an|der|die|das|den|dem|ein|einen|einem)\s+)?"
_LABEL_CALLED = r"(?:(?:label|folder|ordner)\s+(?:(?:called|named|namens)\s+)?)?"
_BEFORE_PLACE = re.compile(
    r"\b(to|into|in|ins|im|under|is|are|zu|unter|ist|kommt)\s+" + _ARTICLES + _LABEL_CALLED + "$",
    re.I,
)
_FOLDER_WORD = re.compile(r"\b(labels?|folders?|ordner)\b", re.I)
# What leads up to the place; not part of the description.
_LEAD_IN = re.compile(
    r"(?:\b(?:should|go|goes|belongs?|be|is|are|filed|put|comes?|kommt|kommen|gehört|gehören|"
    r"sollen?|soll)\b\s*)*(?:\b(?:into|in|ins|im|to|under|zu|unter)\s+)?(?:\b"
    + _ARTICLES
    + r")?(?:\b"
    + _LABEL_CALLED
    + r")?$",
    re.I,
)
# A sender that was said to be one.
_SAID_FROM = (
    r"\b(?:from|von|vom)\s+(?:(?:the|a|our|my|der|die|dem|den|unsere[rmn]?|meine[rmn]?)\s+)*"
)
_OPENING = re.compile(r"^(?:(?:and|und|also|then|please|put|file|bitte)\b[\s,]*)+", re.I)
_FILLER = frozenset(
    "a an the i want need make create add please label labels folder folders called named for "
    "and or in into to new und oder ich möchte will brauche ein eine einen für ordner namens "
    "bitte mache erstelle lege neue neuen neues people admin updates offers".split()
)


def _error(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


# ---- the questions --------------------------------------------------------


def _ask(llm, question: tuple, sentence: str) -> str:
    """One question, with its examples as earlier turns of the chat."""
    system, examples = question
    messages = []
    for said, answer in examples:
        messages.append({"role": "user", "content": "Sentence: " + said})
        messages.append({"role": "assistant", "content": answer})
    messages.append({"role": "user", "content": "Sentence: " + sentence})
    reply = llm.chat(messages=messages, system=system, max_tokens=_ANSWER_TOKENS, temperature=0)
    return (reply.text or "").strip()


def _bare(phrase: str) -> str:
    """Lower case, without quotes, articles and a possessive."""
    phrase = phrase.strip().strip("\"'„“.").lower()
    while _ARTICLE.match(phrase):
        phrase = _ARTICLE.sub("", phrase)
    return re.sub(r"'s$", "", phrase)


def _grounded(answer: str, sentence: str, *, ands: bool = True) -> list[str]:
    """The names in an answer that the sentence has; words side by side are one."""
    said = sentence.lower()
    lines = answer.split("\n")[0]
    parts = re.split(r",|;| and | und | or | oder " if ands else r",|;", lines)
    found = []
    for part in parts:
        part = _bare(part)
        if part and part != "none" and part in said and part not in found:
            found.append(part)
    joined: list[str] = []
    for part in found:
        both = joined and re.search(re.escape(joined[-1]) + r"\s+" + re.escape(part), said)
        if both:
            joined[-1] = both[0]
        elif part not in _PRONOUNS:
            joined.append(part)
    return joined


def _as_said(phrase: str, sentence: str) -> str:
    """The phrase as the user wrote it."""
    found = re.search(re.escape(phrase), sentence, re.I)
    return found[0] if found else phrase


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


# ---- places ---------------------------------------------------------------


def _occurrence(pattern: str, sentence: str) -> tuple[int, int] | None:
    """Where ``pattern`` stands as whole words, rather after "to", "into", "in" and such."""
    spans = [m.span() for m in re.finditer(rf"(?<!\w){pattern}(?!\w)", sentence, re.I)]
    after = [s for s in spans if _BEFORE_PLACE.search(sentence[: s[0]])]
    return (after or spans or [None])[0]


def _name_pattern(name: str) -> str:
    """ "Bills & finance" as said: "&", "and" and "und" count the same."""
    words = re.findall(r"&|[^\s&]+", name)
    return r"\s*".join(
        r"(?:&|and\b|und\b)" if w.lower() in ("&", "and", "und") else re.escape(w) for w in words
    )


def _places(categories: list[dict], answered: list[str], sentence: str) -> list[dict]:
    """``{slug, label, span}`` in the order they stand in; existing names first."""
    existing = {c["slug"]: c for c in categories if c["slug"] != "other"}
    named = []
    for c in existing.values():
        span = _occurrence(_name_pattern(c["label"]), sentence)
        if span:
            named.append((c["slug"], span))
    named.sort(key=lambda n: n[1][0] - n[1][1])  # the longest first

    places: dict[str, dict] = {}
    for phrase in answered:
        span = _occurrence(r"\s+".join(map(re.escape, phrase.split())), sentence)
        if span is None:
            continue
        slug = None
        for name_slug, (start, end) in named:
            if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", sentence[start:end], re.I):
                slug, span = name_slug, (start, end)
                break
        if slug is None:
            slug = _GERMAN.get(phrase)
            if slug not in existing:
                slug = None
        label = existing[slug]["label"] if slug else _capital(sentence[slice(*span)])
        if phrase != "other":
            places.setdefault(slug or phrase, {"slug": slug, "label": label, "span": span})
    return sorted(places.values(), key=lambda p: p["span"])


def _only_opening(text: str) -> bool:
    """Whether nothing but the way into a sentence stands before a place."""
    text = _OPENING.sub("", _LEAD_IN.sub("", text).strip(" ,.;:!?"))
    return all(w in _FILLER for w in re.findall(r"\w+", text.lower()))


def _segments(places: list[dict], sentence: str) -> None:
    """Each place gets the part of the sentence that leads up to it, and the last one the
    rest. If the sentence starts with the first of several places, each gets what follows."""
    spans = [p["span"] for p in places]
    place_first = len(places) > 1 and _only_opening(sentence[: spans[0][0]])
    if place_first:
        starts = [0] + [_LEAD_IN.search(sentence[:first]).start() for first, _ in spans[1:]]
        ends = starts[1:] + [len(sentence)]
    else:
        ends = [end for _, end in spans[:-1]] + [len(sentence)]
        starts = [0] + ends[:-1]
    for place, (first, last), start, end in zip(places, spans, starts, ends, strict=True):
        before, after = sentence[start:first], sentence[last:end]
        # ``own``: the words that are about this place alone.
        own_words = after if place_first else before
        place.update(start=start, end=end, before=before, after=after, own=own_words)


def _place_of(places: list[dict], position: int) -> dict:
    return next((p for p in places if position < p["end"]), places[-1])


def _category(llm, label: str) -> str:
    """The category a new label is offered in."""
    reply = llm.chat(
        messages=[{"role": "user", "content": "Label: " + label}],
        system=_CATEGORY,
        max_tokens=5,
        temperature=0,
    )
    answer = (reply.text or "").strip().lower()
    return next(
        (slug for word, slug in _CATEGORY_WORDS.items() if answer.startswith(word)), "admin"
    )


def _understand(llm, categories: list[dict], sentence: str) -> list[dict]:
    """Every question to the model about one sentence."""
    answered = _grounded(_ask(llm, _PLACES, sentence), sentence, ands=False)
    places = _places(categories, answered, sentence)
    if not places:
        return []
    _segments(places, sentence)
    for place in places:
        place.update(values=[], words=[], senders=[])
    for found in _ADDRESS.finditer(sentence):
        _place_of(places, found.start())["values"].append(found[0].lower())
    words = []
    if _SAYS_WORDS.search(sentence):
        words = _grounded(_ask(llm, _WORDS, sentence), sentence)
    for word in words:
        _place_of(places, sentence.lower().find(word))["words"].append(_as_said(word, sentence))

    names = {p["label"].lower() for p in places} | set(answered)
    for place in places:
        part = sentence[place["start"] : place["end"]] if len(places) > 1 else sentence
        alone = len(places) > 1 and (
            len(re.findall(r"\w+", place["own"])) < 2 or _FOLDER_WORD.search(part)
        )
        only_words = words and not _FROM.search(sentence)
        if not (alone or only_words or place["values"]):
            folder = sentence[slice(*place["span"])].lower()
            reply = _ask(llm, _SENDERS, f"{part.strip(' ,.')}\nFolder: {folder}")
            place["senders"] = [
                _as_said(s, sentence)
                for s in _grounded(reply, sentence)
                if not _ADDRESS.search(s)
                and (s not in names or re.search(rf"{_SAID_FROM}{re.escape(s)}\b", sentence, re.I))
            ]
        if place["slug"] is None:
            place["parent"] = _category(llm, place["label"])
    return places


def _about(place: dict) -> str:
    """The sentence without the place part, if it says something."""
    before = _LEAD_IN.sub("", place["before"])
    text = " ".join(f"{before} {place['after']}".split())
    text = _OPENING.sub("", text.strip(" ,.;:!?")).strip(" ,.;:!?")
    text = re.sub(r"[\s,]+(?:and|und)$", "", text, flags=re.I)
    if all(w in _FILLER for w in re.findall(r"\w+", text.lower())):
        return ""
    return text


# ---- known senders --------------------------------------------------------


def _correspondents(user_id: str) -> list[dict]:
    """Who has written to the user: ``{from_addr, name (the newest), mails, latest}``."""
    return config.get_metadata_store().fetch_all(
        "SELECT lower(s.from_addr) AS from_addr, "
        "(array_agg(s.from_display ORDER BY s.created_at DESC))[1] AS name, "
        "COUNT(*) AS mails, MAX(s.created_at) AS latest FROM signals s "
        "JOIN sources src ON src.id::text = s.source_id AND src.user_id = s.user_id "
        "AND src.source_type = 'imap' "
        # SCOPE-EXEMPT: the owner's own personal mail.
        "WHERE s.user_id = %s AND s.scope = 'personal' AND NOT s.sender_hidden "
        "AND s.from_addr LIKE '%%@%%' GROUP BY lower(s.from_addr)",
        (user_id,),
    )


def _find(rows: list[dict], phrase: str) -> list[dict]:
    words = [w for w in re.findall(r"\w+", phrase.lower()) if len(w) >= 3]
    if not words:
        return []
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        domain = email_moves._domain_of(row["from_addr"])
        key = ("domain", domain) if domain else ("sender", row["from_addr"])
        groups.setdefault(key, []).append(row)
    picks = []
    for (kind, value), group in groups.items():
        name = max(group, key=lambda r: r["latest"])["name"] or ""
        texts = [f"{name} {r['from_addr']}".lower() for r in group]
        if email_taxonomy.can_rule(value) and any(
            all(re.search(rf"(?<![^\W_]){re.escape(w)}", text) for w in words) for text in texts
        ):
            mails = sum(r["mails"] for r in group)
            picks.append({"kind": kind, "value": value, "name": name, "mails": mails})
    picks.sort(key=lambda p: (-p["mails"], p["value"]))
    return picks[:_MAX_PICKS]


def _typed(rows: list[dict], value: str) -> dict:
    """An address or domain the user wrote, with how much mail came from it."""
    kind = "sender" if "@" in value else "domain"

    def meets(addr: str) -> bool:
        if kind == "sender":
            return addr == value
        domain = addr.rsplit("@", 1)[-1]
        return domain == value or domain.endswith("." + value)

    mails = sum(r["mails"] for r in rows if meets(r["from_addr"]))
    return {"kind": kind, "value": value, "name": "", "mails": mails}


# ---- read and save --------------------------------------------------------


def read(user_id: str, sentence: str) -> dict:
    """One sentence as ``{places, note}``. Stores nothing."""
    sentence = " ".join(sentence.split())
    # HARD PRIVACY BOUNDARY: only ever an on-box model.
    model = email_classifier.require_local_model(user_id, task="email_classify")
    if model is None:
        raise _error(503, "no_local_model")
    categories = email_taxonomy.load_taxonomy(user_id)
    deadline = time.monotonic() + _DEADLINE_SECONDS

    def understand() -> list[dict]:
        llm = config.get_llm_provider(model, user_id=user_id)

        def chat(**kw):
            # An abandoned sentence stops asking and gives its permit back.
            if time.monotonic() >= deadline:
                raise TimeoutError
            return llm.chat(**kw)

        return _understand(SimpleNamespace(chat=chat), categories, sentence)

    future = local_llm_task.submit_bounded(understand)
    if future is None:
        raise _error(503, "model_busy")
    try:
        places = future.result(timeout=_DEADLINE_SECONDS)
    except concurrent.futures.TimeoutError:
        raise _error(503, "model_busy") from None
    except Exception as exc:  # noqa: BLE001 - the page offers to try again
        _log.warning("email_own_words_model_failed type=%s", type(exc).__name__)
        raise _error(503, "model_busy") from None

    by_slug = {c["slug"]: c for c in categories}
    enabled = email_taxonomy.enabled_slugs(user_id)
    rows = _correspondents(user_id) if places else []
    out = []
    for place in places:
        slug = place["slug"]
        senders = [{"said": s, "picks": _find(rows, s)} for s in place["senders"]]
        values = [_typed(rows, v) for v in dict.fromkeys(place["values"])]
        found = place["words"] or values or any(s["picks"] for s in senders)
        out.append(
            {
                "slug": slug,
                "on": slug is None or slug in enabled,
                "label": place["label"],
                "parent": by_slug[slug]["parent"] if slug else place["parent"],
                "senders": senders,
                "values": values,
                "words": place["words"],
                "about": "" if found else _about(place),
            }
        )
    return {"places": out, "note": "exception" if _EXCEPTION.search(sentence) else None}


def save(user_id: str, patch, rules) -> dict:
    """The labels and rules the user approved: all of them or none."""
    ms = config.get_metadata_store()
    made: list[str] = []
    try:
        with ms.transaction():
            email_taxonomy.put_taxonomy(user_id, patch)
            for rule in rules:
                match = rule.match.model_dump()
                made += email_taxonomy.add_rule(user_id, match=match, slug=rule.slug)
                if len(made) > _MAX_SAVED:
                    raise HTTPException(status_code=422, detail={"code": "too_many_rules"})
    finally:
        # Also after a rollback: the taxonomy was read, and cached, inside it.
        config.invalidate_email_taxonomy_cache(user_id)
    stored = {r["rule_id"]: r for r in email_taxonomy.list_rules(user_id)}
    return {
        "rules": [
            {k: stored[i][k] for k in ("rule_id", "match", "category")}
            for i in dict.fromkeys(made)
            if i in stored
        ]
    }
