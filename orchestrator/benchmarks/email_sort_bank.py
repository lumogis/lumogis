# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How well the configured on-box model sorts mail: ``python -m benchmarks.email_sort_bank``.

Sixty made-up mails (sender and subject, English and German) with the category each one
belongs in, and for Admin the label. Run it after any change to the questions in
``services/email_sorter.py``. It uses the model that ``email_classify`` resolves to and
refuses a model that is not on this computer. A second, small set measures labels of the
user's own and is counted apart. ``--no-topics`` leaves the household topics out of the
label question, to compare. Not a test; nothing is stored.
"""

# ruff: noqa: E501 - one mail per line

from __future__ import annotations

import argparse
import time

from services import email_classifier
from services import email_sorter
from services import email_taxonomy

# sender name | address | subject | mailing list | category | label in Admin
_MAILS = """
Anna Berger|anna.berger@mail.example|Sunday lunch?||people|
Mark Lewis|mark.l@mail.example|Re: photos from the weekend||people|
Oma Gisela|gisela@post.example|Weihnachten bei uns||people|
Tom Reid|tomreid@mail.example|Can you pick up the kids on Friday?||people|
Julia Klein|julia.klein@post.example|Geburtstag am Samstag||people|
Mrs Carter|h.carter@greenhill-school.example|Ben's reading this week||admin|school
Coach Dan|dan@riverside-fc.example|Training moved to Thursday for the kids||admin|
Peter Hahn|peter@hahn-plumbing.example|Re: the leaking tap, can I come Tuesday?||admin|
Sarah Nguyen|sarah@nguyen-law.example|Re: your question about the contract||admin|
Dr. Weber|praxis@zahnarzt-weber.example|Ihre Frage zur Behandlung||admin|
Neighbour Jo|jo.miller@mail.example|Fence quote, shall we split it?||people|
Lisa from school parents|lisa.p@mail.example|Class trip money, who is collecting?||people|
Bright Energy|billing@bright-energy.example|Your December invoice is ready||admin|bills_finance
City Water|no-reply@citywater.example|Bill 20931: $142.10 due 12 January||admin|bills_finance
Stadtwerke|rechnung@stadtwerke.example|Ihre Jahresabrechnung 2026||admin|bills_finance
Safe Home Insurance|service@safehome.example|Your policy renews on 1 February||admin|insurance_renewal
Allsicher Versicherung|info@allsicher.example|Beitragsanpassung zu Ihrer Police||admin|insurance_renewal
Greenhill School|office@greenhill-school.example|Permission form: please sign by Friday||admin|school
Greenhill School|office@greenhill-school.example|Term 1 fees now due||admin|school
Tax Office|noreply@taxoffice.example|Your notice of assessment||admin|bills_finance
Finanzamt|poststelle@finanzamt.example|Bescheid zur Einkommensteuer||admin|bills_finance
City Council|rates@council.example|Rates notice, second quarter||admin|bills_finance
Northbank|statements@northbank.example|Your monthly statement is available||admin|bills_finance
CarReg|notices@carreg.example|Registration renewal due 14 January||admin|insurance_renewal
MobileOne|billing@mobileone.example|Payment failed, update your card||admin|bills_finance
Hausverwaltung Meyer|info@hv-meyer.example|Nebenkostenabrechnung, bitte prüfen||admin|bills_finance
Parcel Post|tracking@parcelpost.example|Your parcel arrives today||updates|
Paketdienst|noreply@paketdienst.example|Ihre Sendung wurde zugestellt||updates|
ShopTown|orders@shoptown.example|Order 5521 confirmed||updates|
CloudBox|security@cloudbox.example|New sign-in from Chrome on Windows||updates|
CodeHub|notifications@codehub.example|[app] Build failed on main|list|updates|
AirSouth|checkin@airsouth.example|Check-in is open for your flight||updates|
StreamFlix|info@streamflix.example|We changed your plan as requested||updates|
Kalender|calendar@termine.example|Erinnerung: Zahnarzt morgen 9:00||updates|
PhotoApp|no-reply@photoapp.example|Your backup is complete||updates|
Library|notices@library.example|The book you reserved is ready||updates|
Greenhill School|office@greenhill-school.example|School closed on Monday||updates|
Bright Energy|service@bright-energy.example|Planned power outage on 3 January||updates|
Northbank|alerts@northbank.example|You received a payment of $50||updates|
Meine Bank|info@meinebank.example|Neue Öffnungszeiten der Filiale||updates|
ShopTown|deals@shoptown.example|Summer sale: up to 50% off|list|offers|
Modehaus|newsletter@modehaus.example|Nur heute: 30% auf alles|list|offers|
Garden Club|news@garden-club.example|January newsletter: what to plant now|list|offers|
TravelNow|offers@travelnow.example|Cheap flights to Perth from $99|list|offers|
Northbank|news@northbank.example|A credit card with 0% for 12 months|list|offers|
Bright Energy|news@bright-energy.example|Get solar panels, save $800|list|offers|
WineBox|hello@winebox.example|We miss you! Here is 20 dollars|list|offers|
TechDaily|digest@techdaily.example|This week's top stories|list|offers|
Baumarkt|angebote@baumarkt.example|Prospekt der Woche|list|offers|
FitClub|team@fitclub.example|Bring a friend for free in January|list|offers|
Claire Novak|claire.novak@safehome.example|Re: Re: your claim for the broken window||admin|insurance_renewal
Jens Vogt|j.vogt@allsicher.example|AW: Rückfrage zu Ihrem Schaden||admin|insurance_renewal
Priya Shah|priya.shah@northbank.example|Re: our call about your home loan||admin|bills_finance
Amy Stone|a.stone@council.example|Re: tree on the footpath||admin|
Lena Roth|roth@hv-meyer.example|AW: Heizung in der Wohnung||admin|
Bright Energy Support|support@bright-energy.example|Re: Case 8812, meter reading question||admin|
Hr. Lange|lange@steuerbuero-lange.example|Unterlagen für die Steuererklärung||admin|bills_finance
Paul Berger|paul.berger@mail.example|Re: which insurance do you use?||people|
Katrin Voss|katrin.voss@post.example|AW: Umzug, hast du Kartons?||people|
Ravi Patel|ravi.p@mail.example|Money for the concert tickets||people|
"""
BANK = tuple(line.split("|") for line in _MAILS.strip().splitlines())

# A second set: labels of the user's own in Admin, some without a description.
OWN_LABELS = (
    ("own_gesundheit", "Gesundheit", "Ärzte, Apotheke, Krankenkasse"),
    ("own_holidays", "Holidays", "trips we have booked: flights, hotels, campsites"),
    ("own_haus", "Haus", "everything around our house and the people who repair it"),
    ("own_football", "Football", ""),
    ("own_hund", "Hund", ""),
)

# sender name | address | subject | expected own label, or none
_OWN_MAILS = """
Praxis Dr. Sommer|praxis@dr-sommer.example|Ihr Termin am Dienstag|own_gesundheit
Stadt Apotheke|info@stadt-apotheke.example|Ihr Rezept liegt zur Abholung bereit|own_gesundheit
AirSouth|bookings@airsouth.example|Your booking to Hobart is confirmed|own_holidays
Lakeside Camping|office@lakeside-camping.example|Your site for the Easter week|own_holidays
Peter Hahn|peter@hahn-plumbing.example|Quote for the new hot water system|own_haus
Dachdecker Braun|info@dach-braun.example|Angebot für die Reparatur am Dach|own_haus
Riverside FC|secretary@riverside-fc.example|Saturday's match moved to pitch 3|own_football
Coach Dan|dan@riverside-fc.example|Boots and shin pads for the new season|own_football
Tierarztpraxis Vogel|praxis@tierarzt-vogel.example|Impfung für Bello ist fällig|own_hund
Happy Paws|hello@happypaws.example|Your dog's grooming on Friday|own_hund
City Water|no-reply@citywater.example|Bill 20931: $142.10 due 12 January|bills_finance
Sarah Nguyen|sarah@nguyen-law.example|Re: your question about the contract|none
"""
OWN_BANK = tuple(line.split("|") for line in _OWN_MAILS.strip().splitlines())


def own_taxonomy() -> list[dict]:
    """The built-in categories and labels and the five own ones."""
    own = [
        {
            "slug": slug,
            "label": label,
            "enabled": True,
            "is_custom": True,
            "is_protected": False,
            "sort": 0,
            "parent": "admin",
            "hint": hint,
        }
        for slug, label, hint in OWN_LABELS
    ]
    return email_taxonomy.defaults() + own


_CATEGORY_OF = {
    "family_personal": "people",
    "admin": "admin",
    "updates": "updates",
    "promotional_bulk": "offers",
    "school": "admin",
    "insurance_renewal": "admin",
    "bills_finance": "admin",
    "other": "people",  # shown in People
}


def _own_labels_right() -> int:
    categories = own_taxonomy()
    enabled = frozenset(c["slug"] for c in categories)
    email_sorter._taxonomy = lambda user_id: (categories, enabled, [])
    right = 0
    for name, address, subject, label in OWN_BANK:
        found = email_sorter.sort_mail(
            user_id="bench",
            source_id="bench",
            title=subject,
            headers={},
            sender=address,
            sender_name=name,
            body="",
            known=False,
        )
        expected = "admin" if label == "none" else label
        right += found.slug == expected
        if found.slug != expected:
            print(f"  own: {expected} -> {found.slug} | {name} | {subject}")
    return right


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--no-topics", action="store_true", help="leave the household topics out of the question"
    )
    if parser.parse_args(argv).no_topics:
        email_sorter._other_topics = lambda categories: []
    model = email_classifier.require_local_model("bench", task="email_classify")
    if model is None:
        print("No on-box model for email_classify.")
        return 1
    categories = email_taxonomy.defaults()
    enabled = frozenset(c["slug"] for c in categories)
    # The built-in categories and labels, no rules, whatever this install has.
    email_sorter._taxonomy = lambda user_id: (categories, enabled, [])
    replies: list[str | None] = []
    answer = email_sorter._answer

    def record(llm, prompt, names):
        replies.append(answer(llm, prompt, names))
        return replies[-1]

    email_sorter._answer = record

    model_right = sorted_right = hidden = label_right = 0
    started = time.monotonic()
    for name, address, subject, mailing_list, category, label in BANK:
        headers = {"List-Unsubscribe": "<mailto:leave@list.example>"} if mailing_list else {}
        replies.clear()
        found = email_sorter.sort_mail(
            user_id="bench",
            source_id="bench",
            title=subject,
            headers=headers,
            sender=address,
            sender_name=name,
            body="",
            known=False,
        )
        first = replies[0] if replies else None
        model_right += first == category or (first in (None, "unsure") and category == "people")
        result = _CATEGORY_OF.get(found.slug, "?")
        sorted_right += result == category
        hidden += result in ("updates", "offers") and category in ("people", "admin")
        if category == "admin":
            label_right += result == "admin" and found.slug == (label or "admin")
        if result != category:
            print(f"  {category} -> {result} (model: {first}) | {name} | {subject}")

    admin = sum(row[4] == "admin" for row in BANK)
    seconds = time.monotonic() - started
    print(f"model {model}, {seconds:.0f} s")
    print(f"category, model's own answer: {model_right} / {len(BANK)}")
    print(f"category, after the whole sorting: {sorted_right} / {len(BANK)}")
    print(f"People or Admin mail hidden in Updates or Offers: {hidden}")
    print(f"Admin mail in the right label: {label_right} / {admin}")
    own = _own_labels_right()
    print(f"own labels, the right one or none: {own} / {len(OWN_BANK)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
