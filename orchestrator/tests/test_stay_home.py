# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which text stays at home even cleaned (LUM-1126). Made-up people only."""

from __future__ import annotations

import time

import pytest
from services.stay_home import is_health
from services.stay_home import stay_home_reason


def _paper(text: str, name: str = "") -> str | None:
    return stay_home_reason(text, name=name, head=text[:3000], health_allowed=True)


def test_a_money_paper_stays_home():
    text = "Payslip for Maria Lopez\nGross pay 3,100.00  Net pay 2,400.00  Super 356.50"
    assert _paper(text) == "money_paper"
    # Pasted into the question it stays home too.
    assert stay_home_reason(text, health_allowed=True) == "money_paper"


@pytest.mark.parametrize(
    "text",
    [
        "PASSPORT Passport no PA123 Surname CITIZEN Nationality AUS Date of expiry 2030",
        "Driver Licence Class C",
        # No title: known only by its four signs.
        "Surname CITIZEN Given names JANE Date of birth 01.01.1980 Nationality AUS Expiry 2030",
    ],
)
def test_an_identity_document_stays_home(text):
    assert _paper(text) == "id_document"


def test_a_lease_may_go():
    text = (
        "Residential tenancy agreement between Maria Lopez and Ben Okafor. Rent is $520 a week, "
        "the bond is four weeks' rent and the tenant may keep one cat."
    )
    assert _paper(text) is None


def test_a_health_text_stays_home():
    text = "Ben saw the doctor on Monday and was prescribed an antibiotic for the infection."
    assert stay_home_reason(text, health_allowed=False) == "health"


@pytest.mark.parametrize(
    "text",
    ["What can I cook with leeks and potatoes?", "When should we put the bins out this week?"],
)
def test_an_everyday_question_may_go(text):
    assert stay_home_reason(text, health_allowed=False) is None


@pytest.mark.parametrize(
    "text, reason",
    [
        ("How do I renew my passport before a trip?", None),
        ("What is taxable income on a gross salary of $90,000?", None),
        ("Can we claim $300 as a tax refund?", None),
        ("Is my daughter's rash after the antibiotics normal?", "health"),
        ("Meine Tochter hat Fieber, was tun?", "health"),
        ("Was kostet ein Zahnarztbesuch?", "health"),
        ("PASSPORT Passport no PA123 Date of expiry 2030 Nationality AUS", "id_document"),
        ("P<AUSCITIZEN<<JANE<<<<<<<<<<<<<<<<<<<<<<<<<<", "id_document"),
        ("My pay\u00adslip: gross pay 3,100.00 net  pay 2,400.00 super 356.50", "money_paper"),
        ("Payslip: gross pay 3,100.00 net pay 2,400.00 super 356.50", "money_paper"),
    ],
)
def test_typed_text(text, reason):
    assert stay_home_reason(text, health_allowed=False) == reason


def test_a_paper_is_known_by_its_name_or_beginning_not_only_by_the_passage():
    passage = "Ordinary hours 38.00 at 41.20"
    ask = lambda **kw: stay_home_reason(passage, health_allowed=True, **kw)  # noqa: E731
    assert ask(name="", head="Shift plan") is None
    assert ask(name="Payslip_2026-03.pdf", head="Shift plan") == "money_paper"
    assert ask(name="scan.pdf", head="ACME Pty Ltd\nPay slip for March") == "money_paper"
    assert ask(name="Reisepass Ines.pdf", head="") == "id_document"
    # macOS writes "ü" as two characters; PDFs hold invisible hyphens and odd line breaks.
    assert ask(name="Fu\u0308hrerschein.pdf", head="Klasse B") == "id_document"
    assert ask(name="Steuererkla\u0308rung 2025.pdf", head="") == "money_paper"
    assert ask(name="scan.pdf", head="Statement of\nAccount") == "money_paper"


@pytest.mark.parametrize("text", ["_" * 100_000, "a_" * 50_000, "A" * 100_000, "1<" + "A" * 50_000])
def test_a_strange_text_does_not_block_the_server(text):
    start = time.monotonic()
    stay_home_reason(text, health_allowed=False)
    assert time.monotonic() - start < 5  # it took minutes; about 0.2 s now


def test_health_is_the_members_choice_but_papers_are_not():
    text = "The specialist prescribed 20 mg"
    assert is_health(text)
    assert stay_home_reason(text, health_allowed=True) is None
    assert _paper("Bank statement\nPharmacy 20.00") == "money_paper"


_STATEMENT = (
    "Sparkasse Musterstadt, Girokonto\nDatum Vorgang Soll{eur} Haben{eur}\n"
    "02.03. Lastschrift Stadtwerke 82,50\n05.03. Gutschrift 1.950,00\n09.03. Kartenzahlung 23,99"
)


@pytest.mark.parametrize("eur", ["", " EUR", " (€)", " |"])
def test_a_german_statement_with_only_its_two_column_headings_stays_home(eur):
    text = _STATEMENT.format(eur=eur)
    assert stay_home_reason(text, health_allowed=True) == "money_paper"
    assert _paper(text) == "money_paper"
    assert _paper("Soll/Haben") == "money_paper"


@pytest.mark.parametrize(
    "head",
    [
        "Datum;Vorgang;Soll;Haben;Saldo",
        "Datum, Vorgang, Soll, Haben",
        "Soll in EUR Haben in EUR",
        "Soll in € Haben in €",
        "Soll - Haben",
        "Soll (EUR) | Haben (EUR)",
    ],
)
def test_an_account_export_stays_home(head):
    text = head + "\n02.03. 82,50\n05.03. 1.950,00\n09.03. 23,99"
    assert stay_home_reason(text, health_allowed=True) == "money_paper"
    assert _paper(head) == "money_paper"


@pytest.mark.parametrize(
    "text",
    [
        "Wir haben 3 Äpfel, sie kosten 1,20 €, 2,30 € und 3,40 €. Das soll reichen.",
        "Was man haben soll: Mehl 1,20 €, Zucker 2,30 €, Butter 3,40 €.",
        "Der Kuchen soll gut werden, wir haben 1,20 €, 2,30 € und 3,40 € ausgegeben.",
    ],
)
def test_the_verbs_soll_and_haben_are_not_a_statement(text):
    assert stay_home_reason(text, health_allowed=True) is None
    assert _paper(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "Do you have a Rezept für Pfannkuchen?",
        "Please be patient.",
        "I have been patient for weeks",
        "The kids are patient today",
        "He was more patient than me",
        "I am very patient, and I'm patient with Tom",
        "She's patient and they're patient",
        "Please stay patient. It remains so. Remain patient, you are too patient.",
        "Sorry for being impatient, the dog is impatient too.",
        "Impatient children",
        "Wie mache ich Tropfen aus Schokolade?",
        "He's patient, she's patient, it's patient and that's patient.",
        "Who's patient? There's patient and what's patient.",
        "Be patient, atta boy.",
    ],
)
def test_everyday_words_are_not_health(text):
    assert not is_health(text)


@pytest.mark.parametrize(
    "text",
    [
        "We have 40 patients.",
        "The patient is waiting.",
        "Patient: Tom Berg",
        "Der Patient wartet",
        "Die Patientin wartet",
        "Ein Notfallpatient",
        "An outpatient visit",
        "He is a patient there",
        "Rezept vom Montag",
        "Ist das rezeptpflichtig?",
        "Gibt es das rezeptfrei?",
        "Rezept für Antibiotika",
        "Ein Rezept für Schlaftabletten",
        "Ein Rezept für die Pille",
        "Ein Rezept für Cortison",
        "Kortisonsalbe",
        "Augentropfen kaufen",
        "Nasen-Tropfen",
        "Ohrentropfen",
        "I lost my mum's patient file",
        "Mum's patient number 4411",
        "Anna's patient today",
        "Is patient number 4411 right?",
        "The very patient record",
        "more patient records",
        "so patient no. 4",
        "more patient id 7",
        "so patient name",
        "a very patient history",
        "so patient care",
        "so patient notes",
        "so patient summary",
        "was patient at the practice",
        "That was patient of Tom",
        "Is patient: Tom",
        "is patient files",
    ],
)
def test_health_words_stay_health(text):
    assert is_health(text)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("Payslip2026.pdf", "money_paper"),
        ("PayslipMarch.pdf", "money_paper"),
        ("BankStatement_March.pdf", "money_paper"),
        ("PassportScan.pdf", "id_document"),
        ("passport1.pdf", "id_document"),
        ("DriversLicence.pdf", "id_document"),
        # One word in the list, written with a capital in the middle: still read as one.
        ("KontoAuszug.pdf", "money_paper"),
        ("SteuerBescheid.pdf", "money_paper"),
    ],
)
def test_a_file_name_written_as_one_word_is_read(name, reason):
    assert stay_home_reason("", name=name, head="See attached.", health_allowed=True) == reason


@pytest.mark.parametrize(
    "name", ["letter.pdf", "Letter2.pdf", "MeetingNotes2026.pdf", "shoppingList.pdf", "IMG1.pdf"]
)
def test_an_ordinary_name_with_numbers_or_capitals_still_goes(name):
    assert stay_home_reason("", name=name, head="See attached.", health_allowed=False) is None
