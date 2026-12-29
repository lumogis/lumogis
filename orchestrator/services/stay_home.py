# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Text that stays at home even with its names and numbers hidden (LUM-1126).

Bank statements, payslips, tax papers and ID documents never go to an online model; health
goes only when the member turned that on. Word and pattern rules, English and German, no
model and no I/O. They lean to "home": a wrong yes keeps a question local, a wrong no is
still seen by the member in the preview.

The rules look at a **paper** (a document, with its name and beginning) more strictly than at
**typed** text, so that "how do I renew my passport" can be asked online while a passport
cannot be sent.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

Reason = Literal["health", "money_paper", "id_document"]

_I = re.IGNORECASE


def _words(*patterns: str) -> re.Pattern[str]:
    return re.compile(r"(?<![^\W_])(?:" + "|".join(patterns) + r")(?![^\W_])", _I)


# "be patient" is not about a patient: after these words the single word is an adjective.
# "'s" is "is" only after a pronoun: "my mum's patient" owns one.
_NOT_A_PATIENT = (
    "".join(
        rf"(?<!\b{word} )"
        for word in "be been being is are was more very so stay remain too am".split()
    )
    + "".join(rf"(?<!['’]{end} )" for end in ("m", "re"))
    + "".join(rf"(?<!\b{word}['’]s )" for word in "he she it that who there what".split())
)
# Before these it is never an adjective: "patient file", "patient number", "Patient:".
_PATIENT_THING = (
    r"patient(?= ?:| (?:files?|records?|number|no|id|name|summary|history|care|notes|at|of)"
    r"(?![^\W_]))"
)

# A stem takes any ending ("diagnos" -> diagnosis, diagnosed, Diagnose).
_HEALTH = _words(
    # English
    r"diagnos\w*",
    r"symptom\w*",
    r"patients",
    _NOT_A_PATIENT + "patient",
    _PATIENT_THING,
    r"doctors?",
    r"gp",
    r"specialist referral",
    r"physicians?",
    r"surge(?:on|ons|ry|ries|ical)",
    r"hospital\w*",
    r"clinic(?:s|al)?",
    r"nurses?",
    r"medic(?:al|ine|ines|ation|ations|ally)",
    r"prescri(?:be|bed|ption|ptions)",
    r"pharmac\w+",
    r"dos(?:e|es|age)",
    r"\d+\s?(?:mg|mcg|µg|ug|iu|mmol)",
    r"antibiotic\w*",
    r"antidepress\w*",
    r"insulin",
    r"metformin",
    r"ventolin",
    r"ibuprofen",
    r"paracetamol",
    r"panadol",
    r"ritalin",
    r"vaccin\w*",
    r"immuni[sz]\w*",
    r"allerg\w*",
    r"asthma\w*",
    r"diabet\w*",
    r"cancer\w*",
    r"tumou?rs?",
    r"oncolog\w*",
    r"chemo\w*",
    r"cardio\w*",
    r"stroke",
    r"epilep\w*",
    r"dementia",
    r"alzheimer\w*",
    r"parkinson\w*",
    r"autis\w*",
    r"adhd",
    r"depress(?:ion|ed|ive)",
    r"anxiety",
    r"bipolar",
    r"psych(?:iatr|olog|other)\w*",
    r"counsell?ing",
    r"therap(?:y|ies|ist|ists)",
    r"suicid\w*",
    r"self[- ]harm\w*",
    r"addict\w*",
    r"rehab\w*",
    r"pregnan\w*",
    r"miscarriage\w*",
    r"ivf",
    r"midwi\w+",
    r"contracepti\w*",
    r"fertility",
    r"hiv",
    r"hepatitis",
    r"covid\w*",
    r"infect\w*",
    r"fever\w*",
    r"migraines?",
    r"headaches?",
    r"pain(?:s|ful)?",
    r"rash(?:es)?",
    r"injur\w*",
    r"fractur\w*",
    r"blood (?:test|pressure|count|sugar|type)s?",
    r"cholesterol",
    r"x-?rays?",
    r"mri",
    r"ct scan\w*",
    r"ultrasound\w*",
    r"biops\w*",
    r"patholog\w*",
    r"radiolog\w*",
    r"dentists?",
    r"dental",
    r"orthodont\w*",
    r"optometr\w*",
    r"physio\w*",
    r"disabilit\w*",
    r"ndis",
    r"health (?:care|fund|insur\w+|records?|issues?|conditions?|problems?)",
    r"mental health",
    r"next of kin",
    r"ward \d\w*",
    r"carer",
    r"medicare",
    r"sick(?:ness)?",
    r"ill(?:ness|nesses)?",
    r"unwell",
    r"disease\w*",
    # German
    r"krank\w*",
    r"\w*krankheit\w*",
    r"\w*krankenkasse\w*",
    r"\w*krankenversicher\w*",
    r"\w*ärzt\w*",
    r"\w*arzt\w*",
    r"\w*klinik\w*",
    r"patient(?:en|in|innen)",
    r"(?!impatient)\w+patient(?:en|in|innen)?",
    r"\w*befund\w*",
    r"überweisung zum",
    r"facharzt\w*",
    r"medikament\w*",
    r"rezept(?:e|en)? vom",
    r"rezeptpflichtig\w*",
    r"rezeptfrei\w*",
    r"antibiotik\w*",
    r"schlaftablette\w*",
    r"pillen?",
    r"[ck]ortison\w*",
    r"(?:augen|ohren|nasen)-?tropfen",
    r"tablette\w*",
    r"apothek\w*",
    r"\w*impf\w*",
    r"schmerz\w*",
    r"\w*schmerzen",
    r"fieber\w*",
    r"operiert\w*",
    r"\w*therapie\w*",
    r"schwanger\w*",
    r"hebamme\w*",
    r"blutwert\w*",
    r"blutdruck\w*",
    r"blutbild\w*",
    r"krebs\w*",
    r"zahnarzt\w*",
    r"zahnärzt\w*",
    r"röntgen\w*",
    r"pflegegrad\w*",
    r"pflegestufe\w*",
    r"behinder\w*",
    r"schwerbehinder\w*",
    r"allergi\w*",
    r"depression\w*",
    r"verletz\w*",
    r"labor(?:wert|befund)\w*",
    r"arbeitsunfähig\w*",
    r"versichertennummer",
    r"gesundheit\w*",
    r"symptom\w*",
    r"entzündung\w*",
)

_MONEY_TITLE = _words(
    r"bank statements?",
    r"(?:account|transaction|credit card|savings|loan) statement",
    r"statement of account",
    r"pay ?slips?",
    r"pay ?stubs?",
    r"pay advice",
    r"payroll advice",
    r"payment summary",
    r"income statement",
    r"payg(?: withholding)?(?: payment)? summary",
    r"group certificate",
    r"notice of assessment",
    r"notice of amended assessment",
    r"(?:income )?tax returns?",
    r"tax invoice for tax agent",
    r"transaction (?:history|listing)",
    r"kontoauszug\w*",
    r"kontoauszüge\w*",
    r"umsatzübersicht\w*",
    r"kreditkartenabrechnung\w*",
    r"gehaltsabrechnung\w*",
    r"lohnabrechnung\w*",
    r"entgeltabrechnung\w*",
    r"verdienstabrechnung\w*",
    r"bezügemitteilung\w*",
    r"lohnsteuerbescheinigung\w*",
    r"\w*steuerbescheid\w*",
    r"\w*steuererklärung\w*",
    r"depotauszug\w*",
)
_MONEY_SIGN = _words(
    r"opening balance",
    r"closing balance",
    r"available balance",
    r"statement period",
    r"(?:total )?(?:debits|credits)",
    r"gross (?:pay|income|earnings|salary|wages)",
    r"net pay",
    r"taxable income",
    r"tax withheld",
    r"payg",
    r"ytd",
    r"year to date",
    r"superannuation",
    r"super guarantee",
    r"pay period",
    r"pay date",
    r"annual leave (?:balance|accrued)",
    r"tax payable",
    r"tax refund",
    r"medicare levy",
    r"assessable income",
    r"australian taxation office",
    r"ato",
    r"direct debit",
    r"transaction(?:s| date)",
    r"tax file n(?:o|umber)",
    r"tfn",
    r"(?:alter|neuer|anfangs|end)\w*[ -]?(?:kontostand|saldo)",
    r"kontostand",
    r"saldo",
    r"buchungstag",
    r"wertstellung",
    r"valuta",
    r"bruttolohn\w*",
    r"nettolohn\w*",
    r"gesamtbrutto",
    r"steuerbrutto",
    r"bruttogehalt\w*",
    r"nettogehalt\w*",
    r"auszahlungsbetrag",
    r"lohnsteuer",
    r"steuerklasse",
    r"solidaritätszuschlag",
    r"kirchensteuer",
    r"sozialversicherung\w*",
    r"rentenversicherung",
    r"zu versteuerndes einkommen",
    r"finanzamt",
    r"steuernummer",
    r"steuer-?id\w*",
    r"einkommensteuer",
    r"festgesetzt\w*",
)
# "Soll" and "haben" are everyday German verbs. Only the pair of column headings counts, in this
# order and with nothing but signs and the currency between them. It counts as two signs.
_SOLL_HABEN = _words(r"soll(?:(?: in)? ?\(?(?:eur|€)\)?)?[^\w]+haben")
_AMOUNT = re.compile(
    r"(?:[$€£]\s?\d|\d[\d.,]*\s?(?:[$€£]|eur|aud|euro|dollars?)(?![^\W_])|\d[.,]\d{2}(?!\d))", _I
)

_ID_TITLE = _words(
    r"driver'?s?'? licen[cs]e",
    r"driving licen[cs]e",
    r"learner (?:licen[cs]e|permit)",
    r"passport",
    r"medicare card",
    r"identity card",
    r"id card",
    r"proof of age card",
    r"photo card",
    r"birth certificate",
    r"marriage certificate",
    r"citizenship certificate",
    r"visa grant",
    r"working with children",
    r"personalausweis\w*",
    r"reisepass\w*",
    r"führerschein\w*",
    r"geburtsurkunde\w*",
    r"heiratsurkunde\w*",
    r"aufenthaltstitel\w*",
    r"gesundheitskarte\w*",
    r"sozialversicherungsausweis\w*",
)
_ID_SIGN = _words(
    r"licen[cs]e (?:no|number|class)",
    r"licen[cs]e no\.?",
    r"card (?:no|number)",
    r"passport (?:no|number)",
    r"document (?:no|number)",
    r"date of birth",
    r"dob",
    r"place of birth",
    r"nationality",
    r"date of (?:issue|expiry)",
    r"expir(?:y|es)(?: date)?",
    r"valid (?:to|until)",
    r"authority",
    r"surname",
    r"given names?",
    r"sex",
    r"geburtsdatum",
    r"geburtsort",
    r"staatsangehörigkeit",
    r"ausstellungsdatum",
    r"gültig bis",
    r"behörde",
    r"ausweisnummer",
    r"familienname",
    r"vornamen?",
    r"fahrerlaubnis\w*",
)
_MRZ = re.compile(r"(?:[A-Z0-9]{0,44}<){5,}|\b[PIAC][A-Z<][A-Z]{3}[A-Z<]+<<")

# Where one name runs two words together: "Payslip2026", "PassportScan".
_JOINED = re.compile(r"(?<=[^\W\d_])(?=\d)|(?<=[a-zäöüß])(?=[A-ZÄÖÜ])")

_HEAD = 600
_ID_HEAD = 100


def _distinct(pattern: re.Pattern[str], text: str) -> int:
    return len({m.casefold() for m in pattern.findall(text)})


def _money_signs(text: str) -> int:
    return _distinct(_MONEY_SIGN, text) + (2 if _SOLL_HABEN.search(text) else 0)


def _plain(text: str) -> str:
    """One spelling, no invisible hyphens, single spaces: "Pay\\u00adslip" is "Payslip".

    "_" becomes a space as well. It counts as a letter for ``\\w`` and as a border here, and a
    long row of it would make the patterns below take minutes.
    """
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return re.sub(r"[\s_]+", " ", text)


def is_health(text: str) -> bool:
    return _HEALTH.search(_plain(text)) is not None


def _spaced(name: str) -> str:
    """A file name as words: "Payslip_2026-03.pdf" reads like "Payslip 2026 03 pdf".

    A name with words run together is read a second time with them apart: "KontoAuszug" is one
    word of the rules, "BankStatement" is two.
    """
    name = _plain(name)
    readings = dict.fromkeys((name, _JOINED.sub(" ", name)))
    return "\n".join(re.sub(r"[\W_]+", " ", reading) for reading in readings)


def stay_home_reason(
    text: str, *, name: str = "", head: str | None = None, health_allowed: bool
) -> Reason | None:
    """Why this text may not go online, or ``None``.

    For a paper give ``head``, the beginning of the whole document (``text`` may be one passage
    from its middle), and ``name``. Without ``head`` the text counts as typed.
    """
    text = _plain(text)
    head = None if head is None else _plain(head)
    whole = text if head is None else f"{_spaced(name)}\n{head}\n{text}"
    if _MRZ.search(whole):
        return "id_document"
    if head is None:
        if _ID_TITLE.search(text) and _distinct(_ID_SIGN, text) >= 2:
            return "id_document"
        signs = _money_signs(text)
        some = signs >= 2 or _MONEY_TITLE.search(text)
        if signs >= 3 or (some and len(_AMOUNT.findall(text)) >= 3):
            return "money_paper"
    else:
        # A lease names the licence it was signed with; only an ID document starts with it.
        if _ID_TITLE.search(f"{_spaced(name)}\n{head[:_ID_HEAD]}"):
            return "id_document"
        if _distinct(_ID_SIGN, whole) >= 4:
            return "id_document"
        if _MONEY_TITLE.search(f"{_spaced(name)}\n{head[:_HEAD]}") or _money_signs(whole) >= 2:
            return "money_paper"
    if not health_allowed and is_health(whole):
        return "health"
    return None
