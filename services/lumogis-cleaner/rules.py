# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: E501 - a pattern is easier to read in one piece
"""Lumogis's own patterns for numbers, addresses, amounts and announced names (English, German).

Measured in LUM-1123. They hide too much rather than too little. Every pattern runs with a time
limit; one that runs out raises ``TimeoutError``, and the request then fails instead of returning a
shorter list. ``Span`` is ``(start, end, label)``; the labels are mapped to item types in ``detect``.
"""

from __future__ import annotations

import collections
import unicodedata
from bisect import bisect_right

import regex as re

Span = tuple[int, int, str]

# ``concurrent`` lets other threads (the health check) run while a pattern does.
LIMIT = {"timeout": 1.0, "concurrent": True}

# Letters of every script, not only the ones of English and German: names come from anywhere.
_L = r"\p{L}\p{M}"
_U = r"\p{Lu}"
_l = r"\p{Ll}"
_MONTH = r"(?:jan|feb|mar|mär|apr|may|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-zä]*\.?"
_DATE = (
    rf"(?:\d{{1,2}}\s?[/.\-]\s?\d{{1,2}}\s?[/.\-]\s?(?:\d{{4}}|\d{{2}})|\d{{4}}-\d\d-\d\d"
    rf"|\d{{1,2}}(?:st|nd|rd|th|\.)?\s?{_MONTH}\s?\d{{2,4}}|{_MONTH}\s\d{{1,2}}(?:st|nd|rd|th)?,?\s\d{{4}})"
)
DATE = re.compile(rf"(?i)(?<![\w/.-]){_DATE}(?![\w/-])")
BIRTH = re.compile(r"(?i)\b(?:born|birth|birthday|d\.?o\.?b|geb|geboren\w*|geburt\w*|b\.)")

_NUM_WORD_EN = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen"
    r"|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
    r"|hundred|thousand|million|grand)"
)
_NUM_WORD_DE = r"[a-zäöüß]*(?:hundert|tausend|million|zehn|zwanzig|dreißig|ßig|zig)[a-zäöüß]*"
_AMOUNT = r"\d[\d.,’' ]*\d|\d"
_CUR = r"(?:AUD|USD|NZD|EUR|GBP|CHF|A\$|[$€£])"
_CUR_AFTER = r"(?:dollars?|bucks|cents?|euros?|eur|aud|€|\$|grand|cent|mio|tsd)"
_PER = r"(?:(?:a|per|pro|im|/)\s?(?:week|fortnight|month|year|hour|day|woche|monat|jahr|stunde|tag)|pw|p\.w\.|pcm|p\.a\.|inc\.?\s?gst|\+\s?gst|incl\.?\s?gst)"

STREET_EN = (
    r"(?:street|str|st|road|rd|avenue|ave|av|crescent|cres|cr|court|crt|ct|drive|drv|dr|place|pl"
    r"|lane|ln|terrace|tce|parade|pde|close|cl|way|highway|hwy|boulevard|blvd|bvd|grove|gr|circuit"
    r"|cct|esplanade|esp|square|sq|rise|walk|loop|track|quay|mews|row|view|vista|gardens|gdns)"
)
_STATE = r"(?:QLD|NSW|VIC|SA|WA|TAS|ACT|NT|Queensland|Victoria)"
_TOWN = rf"[{_L}'’.\-]+(?:[ ][{_L}'’.\-]+){{0,2}}"
_TAIL_EN = rf"(?:,\s(?-i:[{_U}])[{_L}'’\-]+(?![{_L}]|[ ][{_L}])|[\s,]+(?:{_TOWN}[\s,]+)?(?:{_STATE}\b(?:[\s,]+\d{{4}}\b)?|\d{{4}}\b))?"
# A German town ends with its last capitalised word: "24103 Kiel ist seit Montag" is not a town.
_TOWN_DE = rf"(?:(?:bad|sankt|st\.)[ ])?[{_L}'’\-]+(?:[ ](?:(?:am|an der|in|im|ob der|a\.\s?d\.|bei)[ ])?(?-i:[{_U}])[{_L}'’\-]+){{0,2}}"
_TAIL_DE = rf"(?:[\s,]+(?:D-)?\d{{5}}\s+{_TOWN_DE})?"

RULES: list[tuple[str, str]] = [
    # After a dot with a gap only a short small ending belongs to the address ("web. de"); a
    # capital starts the next sentence.
    (
        "EMAIL",
        r"(?<![\w.+\-])[\w.+\-]++\s?@\s?[\w\-]+(?:\.[\w\-]+|\s\.\s?[\w\-]+|\.\s[a-z]{2,4}\b)+",
    ),
    # Whatever touches an @, also without an ending or with a gap a scan left behind
    # ("jo@mail. example.com"). A lone "@" between two gaps is a price or a place, not an address,
    # and a line that starts with "@" takes nothing from the line above. After a dot with a gap
    # the ending is small letters, so "E.g." and "Z.B." start the next sentence.
    (
        "EMAIL",
        r"(?<![\w.+\-])[\w.+\-]++(?:@\s?|[ \t]@)[\w\-]+(?:\.[\w\-]+)*(?:\.\s[\w\-]+(?:\.[\w\-]+)*\.(?-i:[a-z]{2,}))?",
    ),
    (
        "EMAIL",
        r"(?i)[\w.+\-]+\s?[\[(]?\s?\bat\b\s?[\])]?\s?[\w\-]+\s?[\[(]?\s?(?:\bdot\b|\bpunkt\b)\s?[\])]?\s?\w+(?:\s(?:dot)\s\w+)?",
    ),
    ("URL", r"(?i)\b(?:https?://|www\.)\S+"),
    ("USERNAME", r"(?<![\w.])@[\w.\-]{3,}"),
    # Any run of digit groups with six or more digits, whatever separates them. Letters that a
    # scanner confuses with digits are allowed inside.
    (
        "NUMBER",
        r"(?<![\w])[+(]{0,2}(?:[\dOolISB]*\d[\dOolISB]*)(?:[ \t\-./()]{1,3}(?:[\dOolISB]*\d[\dOolISB]*))*(?![\w])",
    ),
    # A code that mixes letters and digits: licences, passports, policies, meter numbers.
    (
        "CODE",
        r"(?<![\w])(?=[\w\-/]*\d)(?=[\w\-/]*[A-Za-z])[A-Za-z0-9]+(?:[\-/][A-Za-z0-9]+)*(?![\w])",
    ),
    ("CODE", r"\b[A-Z]{1,3}[ \-]?\d(?:[ ]?[\dOlISB]){4,}\b"),
    ("IBAN", r"\b[A-Z]{2}[ ]?[\dOIlSB]{2}(?:[ ]?[A-Z0-9]{2,4}){3,8}\b"),
    ("MRZ", r"\S*<<\S*"),
    (
        "PLATE",
        r"\b\d{3}[ \-·]?[A-Z]{2,3}\b|\b[A-Z]{2,3}[ \-·]?\d{2,3}[ \-]?[A-Z]{0,2}\b|\b[A-ZÄÖÜ]{1,3}[ \-][A-Z]{1,2}[ \-]?\d{1,4}[EH]?\b",
    ),
    ("MONEY", rf"(?i)(?:{_CUR}\s?)(?:{_AMOUNT})(?:\s?(?:k|m|mio|tsd)\b)?(?:,-|\.-)?"),
    (
        "MONEY",
        rf"(?i)(?<![\w])(?:{_AMOUNT})\s?(?:k|mio\.?|tsd\.?)?\s?(?:{_CUR_AFTER}(?![\w])|{_PER})",
    ),
    ("MONEY", r"(?i)(?<![\w])\d+(?:[.,]\d+)?k\b"),
    ("MONEY", r"(?<![\w.,])(?:\d{1,3}(?:[.,’ ]\d{3})+|\d+)[.,]\d\d(?![\w%]|[.,]\d)"),
    ("MONEY", r"(?<![\w.,])\d{1,3}(?:[.,]\d{3})+(?![\w%]|[.,]\d)"),
    (
        "MONEY",
        rf"(?i)\b(?:{_NUM_WORD_EN}|a|half)(?:[ \-]+(?:and[ ]+)?(?:{_NUM_WORD_EN}|a|half))*[ ]+(?:dollars?|bucks|cents|euros?|grand|k)\b",
    ),
    ("MONEY", rf"(?i)\b(?:{_NUM_WORD_EN}[ \-]+(?:and[ ]+)?)+(?:hundred|thousand|million|grand)\b"),
    (
        "MONEY",
        rf"(?i)\b(?:{_NUM_WORD_DE}|zwei|drei|vier|fünf|sechs|sieben|acht|neun|elf|zwölf)\s(?:euro|cent|mark)\b",
    ),
    (
        "ADDR",
        rf"(?i)\b(?:(?:unit|u|apt|apartment|flat|shop|suite|level|lot)\.?\s?\d+[a-z]?\s?[,/]?\s*)?(?:\d+[a-z]?\s?[/\-]\s?)?\d+[a-z]?,?\s+(?:[{_L}'’\-]+\s){{1,3}}{STREET_EN}\b\.?{_TAIL_EN}",
    ),
    (
        "ADDR",
        rf"\b(?:[A-Z][{_L}'’\-]+\s){{1,3}}(?:Street|St|Road|Rd|Avenue|Ave|Crescent|Cres|Drive|Lane|Terrace|Tce|Parade|Pde|Highway|Hwy|Court|Ct)\b{_TAIL_EN}",
    ),
    (
        "ADDR",
        rf"(?i)\b(?:unit|apt|apartment|flat|lot)\.?\s?\d+[a-z]?\b(?:[ ](?:[{_L}'’\-]+[ ]){{1,3}}{STREET_EN}\b)?{_TAIL_EN}",
    ),
    ("ADDR", rf"(?i)\b(?:g\.?p\.?o\.?|p\.?o\.?|locked)\s?(?:box|bag)\s?\d+{_TAIL_EN}"),
    ("ADDR", rf"(?i)\bpostfach\s?[\d ]+{_TAIL_DE}"),
    (
        "ADDR",
        rf"(?i)(?<![\w])[{_L}\-]*(?:straße|strasse|str\.|str|weg|platz|allee|gasse|ring|damm|ufer|steig|pfad|markt|berg|hof|chaussee|graben|wall|stieg|busch|feld|garten|park)\s?\d{{1,4}}\s?[a-h]?\b{_TAIL_DE}",
    ),
    (
        "ADDR",
        rf"(?i)\b[{_L}\-]+(?:er|sche)\s(?:straße|strasse|str\.|weg|platz|allee|ring|damm|ufer|chaussee)\s?\d{{1,4}}\s?[a-h]?\b{_TAIL_DE}",
    ),
    (
        "ADDR",
        rf"\b(?:Am|An der|An den|Im|In der|In den|Auf dem|Auf der|Zum|Zur|Beim|Hinter der|Unter den|Vor dem|AM|AN DER|IM|ZUM|ZUR)\s(?:[A-ZÄÖÜ][{_L}\-]+\s){{1,2}}\d{{1,4}}\s?[a-h]?\b{_TAIL_DE}",
    ),
    (
        "ADDR",
        rf"\b(?:D-)?\d{{5}}\s+[A-ZÄÖÜ][{_L}\-]+(?:\s(?:am|an der|im|ob der|a\.\s?d\.|bei)\s[A-ZÄÖÜ][{_L}\-]+)?",
    ),
    ("ADDR", rf"\b[A-Z][{_L}'’\-]+(?:\s[A-Z][{_L}'’\-]+){{0,2}},?\s+{_STATE}\b(?:,?\s+\d{{4}}\b)?"),
]
COMPILED = [(kind, re.compile(rx)) for kind, rx in RULES]

# A word that announces an identifier; the next token holding a digit is hidden, however short.
CONTEXT = re.compile(
    r"(?i)\b(?:bsb|acc(?:oun)?t|a/c|konto\w*|card|karte\w*|visa|mastercard|ending(?: in)?|endet auf|endend auf|endziffern?"
    r"|tfn|tax file|abn|medicare|crn|licen[cs]e|führerschein\w*|passport|pass(?:nummer|-nr)|reisepass\w*|ausweis\w*|personalausweis\w*"
    r"|steuer\w*|st\.?-?nr|idnr|versicherten\w*|versicherungs\w*|kv-nr|kundennummer|kunden-?nr|vertrags\w*|mitglieds\w*|rechnungs\w*"
    r"|aktenzeichen|az|policy|claim|invoice|inv|booking|reference|ref|receipt|quote|member(?:ship)?|patient|ur|urn|mrn|nmi|meter|zähler\w*"
    r"|customer|client|student|enrol\w*|file|case|job|order|rego|registration|kennzeichen|vin|phone|ph|tel|telefon|mobile?|mob|handy|fax|call|ring|text|ruf\w*)"
    r"\b[ \t]{0,20}(?:(?:no|nr|num|number|nummer|id|code|#)\b\.?)?[ \t]{0,20}(?:is|was|ist|lautet|:|\.|#|-|–){0,4}\s{0,20}"
    r"((?-i:[A-Z]{0,3})[ \-]?[\dOlI]*\d[\dOlI]*(?:[ \-/.]{1,2}[\dOlI]*\d[\dOlI]*)*(?-i:[A-Z]{0,2})\b|(?-i:[A-Z0-9]*\d[A-Z0-9\-/]*))"
)
BOOKING = re.compile(
    r"(?:(?i:booking|pnr|reservation|buchung\w*|reservierung\w*|confirmation)\b[^\n]{0,20}?)\b([A-Z0-9]{6})\b"
)

# A dot belongs to a name only after a short form ("J.", "St."), else it ends the sentence.
_SHORT = r"(?:Chr|Joh|Jos|Geo|Gertr|Friedr|Wilh|Theod|Benj|Chas|Thos|Ing|Dipl|Med)"
_NAME = rf"(?:[{_U}][{_L}]?|{_SHORT})\.|[{_U}][{_L}'’\-]*"
# "I" is the writer, not the next part of a name: "Hi Anna I'm late", "tell Mrs Berg I will".
_NOT_I = r"(?!(?-i:I)(?![.\-\p{L}]))"
TITLE = re.compile(
    r"\b(?:Mr|Mrs|Ms|Miss|Mx|Dr|Prof|A/Prof|Sir|Herrn?|Frau|Fr|Hr|Onkel|Tante|Oma|Opa|Aunt|Auntie|Uncle|Nanna|Nana|Grandma|Grandpa|Pastor|Coach)\b\.?"
    rf"(?:\s(?:Dr|Prof)\b\.?)*[ \t]+((?:{_NAME})(?:[ \t]+{_NOT_I}(?:von|van|de|der|den|zu|al|bin|{_NAME})){{0,3}})"
)
TITLE_LC = re.compile(
    rf"\b(?:mr|mrs|ms|miss|dr|herr|frau|oma|opa|aunty?|uncle|nanna|onkel|tante)\.?[ ]([{_L}'’\-]{{2,}})"
)
SPEAKER = re.compile(
    rf"(?m)^[ \t>]*(?:\[[^\]\n]*\]\s*)?([{_L}][{_L}'’.\-]*(?:[ ][{_L}][{_L}'’.\-]*){{0,2}})(?:\s?\([^)\n]*\))?:(?=\s)"
)
SPEAKER_INLINE = re.compile(rf"(?<=[ ])([{_l}][{_L}'’\-]+):(?=\s[a-z])")
SIGN_OFF = re.compile(
    r"(?im)(?:regards|cheers|thanks|thank you|love|sincerely|faithfully|xx?|grüße[n]?|gruß|grüßen|gruss|dein|deine|euer|eure|lg|vg|mfg|danke|bis bald)[,.! ]*\n+[ \t]*"
    rf"((?-i:[{_U}])[{_L}'’.\-]*(?:[ ][{_L}'’.\-]+){{0,3}})[ \t]*$"
)
GREETING = re.compile(
    rf"(?im)\b(?:hi|hello|hey|dear|hallo|liebe[rs]?|moin|g'day|guten (?:tag|morgen|abend)|servus)[ ]+({_NOT_I}(?-i:[{_U}])[{_L}'’\-]+(?:[ ]{_NOT_I}(?-i:[{_U}])[{_L}'’\-]+){{0,2}})"
)
ORG = re.compile(
    rf"\b((?:[{_U}0-9][{_L}0-9'’&.\-]*\s(?:(?:and|und|of|&|der|für)\s)?){{1,4}}"
    r"(?:Pty(?:\sLtd)?|Ltd|GmbH(?:\s&\sCo\.?\sKG)?|KG|e\.\s?V\.|AG|UG|OHG|GbR|School|College|Kindergarten|Kinder|Childcare|Preschool|Academy|Primary|High|"
    r"Plumbing|Roofing|Electrical|Joinery|Builders?|Building|Constructions?|Carpentry|Landscaping|Painting|Dental|Dentistry|Medical|Clinic|Practice|Pharmacy|Physio\w*|"
    r"Lawyers|Legal|Solicitors|Realty|Property|Properties|Real\sEstate|Accounting|Motors|Club|Church|"
    r"Grundschule|Gymnasium|Realschule|Gesamtschule|Kita|Praxis|Apotheke|Kanzlei|Verein|Sanitär|Dachdecker\w*|Elektro\w*|Hausverwaltung)\b)"
)
ORG_DE = re.compile(
    rf"\b((?:Grundschule|Gymnasium|Realschule|Gesamtschule|Kita|Kindergarten|Praxis|Apotheke|Kanzlei|Hausverwaltung|Autohaus|Bäckerei|Tischlerei|Schreinerei|St\.?|Saint)\s(?:(?:am|an der|im|zum|zur|Dr\.)\s)?[A-ZÄÖÜ][{_L}'’\-]+(?:\s[A-ZÄÖÜ][{_L}'’\-]+)?)"
)

# Words that must not be treated as a name when a name rule or a repeat would catch them.
NOT_NAMES = set(
    """q a frage antwort user assistant ich du sie er wir ihr you me i we they the and und der die das ein eine for from to cc bcc subject betreff von an re aw fwd date sent
    gesendet datum name address anschrift adresse phone tel telefon email mail mobile account customer total summe note notes hinweis ps nb re all everyone team alle zusammen
    sir madam damen herren customer kunde kundin parents eltern families mum mom dad mama papa oma opa nan nanna grandma grandpa mr mrs ms dr herr frau miss prof
    will may mark rose grace hope sunny bill art dawn summer june april august day state school street road high primary general dear hello hi thanks cheers
    tenant lessor landlord mieter vermieter client owner patient employee employer rent bond kaution miete item description amount balance opening closing yes no ja nein ok
    medicare centrelink woolworths coles bunnings telstra australia deutschland queensland victoria germany""".split()
)


# Printed form words that the name finder takes for names ("Steuernummer", "Policy holder").
FORM = re.compile(
    r"(?i)^(?:our|your|ref|policy|holder|tax|file|enrolment|concession|fees?|kennzeichen|halter|client|g'day"
    r"|sagt|passport|licen[cs]e|statement|contact|details|employee|issued?|expiry|nationality|given|surname|vorname|nachname)$"
    r"|(?:nummer|datum|bescheid|vertrag|straße|schein|ausweis)$"
)


def fold(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    ).lower()


def is_year_or_small(s: str) -> bool:
    return bool(re.fullmatch(r"(?:19|20)\d\d(?:\s?[/\-–]\s?(?:(?:19|20)?\d\d))?", s.strip()))


def rule_spans(text: str) -> list[Span]:
    """Everything the patterns find, unmerged."""
    spans: list[Span] = []
    dates = [(m.start(), m.end()) for m in DATE.finditer(text, **LIMIT)]
    starts = [a for a, _ in dates]

    def in_date(a: int, b: int) -> bool:
        i = bisect_right(starts, a) - 1
        return i >= 0 and b <= dates[i][1] + 1

    for a, b in dates:
        year = re.findall(r"\d+", text[a:b])
        full = max((int(y) for y in year if len(y) == 4), default=0)
        if BIRTH.search(text[max(0, a - 45) : a]) or 1900 < full <= 2019:
            spans.append((a, b, "DOB"))
    for kind, rx in COMPILED:
        for m in rx.finditer(text, **LIMIT):
            a, b, s = m.start(), m.end(), m[0]
            if kind in ("NUMBER", "CODE", "MONEY") and in_date(a, b):
                continue
            if kind == "NUMBER":
                digits = sum(c.isdigit() for c in s)
                if digits < 6 or is_year_or_small(s):
                    continue
            if kind == "IBAN" and sum(c.isdigit() for c in s) < 8:
                continue
            if kind == "PLATE" and re.match(r"(?i)(?:bsb|abn|acn|tfn|crn|dob|nmi|urn?|gst|§)", s):
                continue
            if kind == "CODE":
                if re.match(r"(?:BSB|ABN|ACN|TFN|CRN|NMI|URN?|MRN|REF|NO)\b", s):
                    continue  # the announced number is caught by CONTEXT, the word stays readable
                if len(s) < 5 or sum(c.isdigit() for c in s) < 2 and not s.isupper():
                    continue
                if re.fullmatch(
                    r"(?i)\d+(?:kg|km|ml|cm|mm|kwh|mb|gb|am|pm|min|th|st|nd|rd|er|jährige[rn]?)", s
                ):
                    continue
            spans.append((a, b, kind))
    for rx, kind in ((CONTEXT, "NUMBER"), (BOOKING, "CODE")):
        for m in rx.finditer(text, **LIMIT):
            a, b = m.span(1)
            if not in_date(a, b) and not is_year_or_small(m[1]):
                spans.append((a, b, kind))
    # "Mother:" on a form and "mia:" in a chat look alike; a chat speaker comes back or writes small.
    speakers = collections.Counter(m[1].lower() for m in SPEAKER.finditer(text, **LIMIT))
    for rx in (TITLE, TITLE_LC, SPEAKER, SPEAKER_INLINE, SIGN_OFF, GREETING):
        for m in rx.finditer(text, **LIMIT):
            if rx is SPEAKER and speakers[m[1].lower()] < 2 and not m[1][0].islower():
                if not re.match(r"\s[\p{Ll}]", text[m.end() : m.end() + 2]):
                    continue
            words = re.findall(rf"[{_L}'’\-]+", m[1])
            if words and not all(w.lower() in NOT_NAMES for w in words):
                spans.append((*m.span(1), "PERSON"))
    for rx in (ORG, ORG_DE):
        spans += [(*m.span(1), "ORG") for m in rx.finditer(text, **LIMIT)]
    return spans


def repeats(text: str, spans: list[Span]) -> list[Span]:
    """A name found once is hidden everywhere in the same chat, also in lower case."""
    words = set()
    for a, b, kind in spans:
        if kind in ("PERSON", "HOUSE"):
            words |= {w.lower() for w in re.findall(rf"[{_L}]+(?:['’\-][{_L}]+)*", text[a:b])}
    words = {re.sub(r"['’]s$", "", w) for w in words}
    words = {w for w in words if len(w) >= 3 and w not in NOT_NAMES and not FORM.search(w)}
    if not words:
        return []
    rx = re.compile(
        rf"(?i)(?<![{_L}])(?:{'|'.join(map(re.escape, sorted(words, key=len, reverse=True)))})(?![{_L}])"
    )
    return [(*m.span(), "REPEAT") for m in rx.finditer(text, **LIMIT)]
