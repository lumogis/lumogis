# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How well the configured on-box model reads labels and rules said in words, and finds
topics for suggested labels: ``python -m benchmarks.email_words_bank``.

Made-up sentences (English and German), label names with the category each belongs in, and
mails with their household topic. Run it after any change to the questions in
``services/email_own_words.py`` or ``services/email_label_ideas.py``. It uses the model
that ``email_classify`` resolves to and refuses a model that is not on this computer. Not a
test; nothing is stored.

The questions were tuned on :data:`TUNED`. :data:`UNSEEN` was written before the tuning and
not used for it: keep it that way, it is the number that counts.
"""

# ruff: noqa: E501 - one case per line

from __future__ import annotations

import time

import config
from services import email_classifier
from services import email_label_ideas
from services import email_own_words
from services import email_taxonomy

# sentence, [(names the place may have, senders, words in the subject)]; [] = nothing usable
TUNED = (
    (
        "Everything from Greenhill School goes into School.",
        [(("school",), ["greenhill school"], [])],
    ),
    (
        "Mail from billing@brightenergy.com should go to Bills.",
        [(("bills", "bills and finance"), ["billing@brightenergy.com"], [])],
    ),
    (
        "I want a label Kids sports for mail from the football club and the swimming school.",
        [(("kids sports",), ["football club", "swimming school"], [])],
    ),
    ("Bills from the energy company go under House.", [(("house",), ["energy company"], [])]),
    (
        "If the subject says invoice or receipt, put it in Bills and finance.",
        [(("bills and finance",), [], ["invoice", "receipt"])],
    ),
    (
        "Make labels for School, House and Travel.",
        [(("school",), [], []), (("house",), [], []), (("travel",), [], [])],
    ),
    ("All newsletters go to Offers.", [(("offers",), [], [])]),
    (
        "Everything from amazon.com and ebay.com is Shopping.",
        [(("shopping",), ["amazon.com", "ebay.com"], [])],
    ),
    ("Mail from my sister Anna goes to People.", [(("people",), ["anna"], [])]),
    ("Put everything about our holiday bookings into Travel.", [(("travel",), [], [])]),
    ("Anything with the word parking fine goes to Car.", [(("car",), [], ["parking fine"])]),
    (
        "Letters from the tax office and from our accountant go into Taxes.",
        [(("taxes",), ["tax office", "accountant"], [])],
    ),
    (
        "Mail from the landlord is House, mail from the dentist is Health.",
        [(("house",), ["landlord"], []), (("health",), ["dentist"], [])],
    ),
    ("Amazon order confirmations go to Shopping.", [(("shopping",), ["amazon"], [])]),
    (
        "Never show me adverts from Zalando in People, they belong in Offers.",
        [(("offers",), ["zalando"], [])],
    ),
    ("I don't like messy inboxes.", []),
    ("Please delete everything older than a year.", []),
    ("Mail from GitHub goes to Updates.", [(("updates",), ["github"], [])]),
    ("Create a label called Volunteering in People.", [(("volunteering",), [], [])]),
    (
        "The insurance company's mail goes to Insurance.",
        [(("insurance",), ["insurance company"], [])],
    ),
    ("Alles von der Grundschule kommt in Schule.", [(("schule", "school"), ["grundschule"], [])]),
    (
        "Mails von rechnung@stadtwerke.de sollen zu Haus.",
        [(("haus",), ["rechnung@stadtwerke.de"], [])],
    ),
    ("Rechnungen vom Stromanbieter gehören zu Haus.", [(("haus",), ["stromanbieter"], [])]),
    (
        "Wenn im Betreff Rechnung oder Mahnung steht, dann in Rechnungen.",
        [(("rechnungen", "bills and finance"), [], ["rechnung", "mahnung"])],
    ),
    (
        "Ich möchte Ordner für Steuern, Auto und Urlaub.",
        [(("steuern",), [], []), (("auto",), [], []), (("urlaub",), [], [])],
    ),
    (
        "Alles von amazon.de und otto.de ist Einkaufen.",
        [(("einkaufen",), ["amazon.de", "otto.de"], [])],
    ),
    (
        "Post vom Finanzamt und vom Steuerberater kommt in Steuern.",
        [(("steuern",), ["finanzamt", "steuerberater"], [])],
    ),
    (
        "Mails vom Fußballverein in ein Label Sport der Kinder.",
        [(("sport der kinder",), ["fußballverein"], [])],
    ),
    ("Werbung von Zalando gehört zu Angebote.", [(("angebote", "offers"), ["zalando"], [])]),
    ("Ich finde mein Postfach unübersichtlich.", []),
    ("Alles rund um unsere Urlaubsbuchungen kommt in Reisen.", [(("reisen",), [], [])]),
    (
        "Mails von meiner Schwester Anna gehören zu Personen.",
        [(("personen", "people"), ["anna"], [])],
    ),
)

# Written before the tuning and never used for it.
UNSEEN = (
    (
        "Put mail from the kindergarten into a label called Kita.",
        [(("kita",), ["kindergarten"], [])],
    ),
    ("Medical stuff from Dr Weber belongs in Health.", [(("health",), ["dr weber"], [])]),
    (
        "Anything from support@ikea.com should be filed under Furniture.",
        [(("furniture",), ["support@ikea.com"], [])],
    ),
    ("Tickets and boarding passes go to Trips.", [(("trips",), [], [])]),
    (
        "Mail from Netflix and Spotify goes into Subscriptions.",
        [(("subscriptions",), ["netflix", "spotify"], [])],
    ),
    (
        "When the subject contains reminder, use the label Reminders.",
        [(("reminders",), [], ["reminder"])],
    ),
    (
        "I need labels for Work, Garden and Music lessons.",
        [(("work",), [], []), (("garden",), [], []), (("music lessons",), [], [])],
    ),
    ("The bank's emails go into Bills and finance.", [(("bills and finance",), ["bank"], [])]),
    ("Can you make my email nicer?", []),
    ("Emails from my mum Susan should be in People.", [(("people",), ["susan"], [])]),
    ("Everything the car insurance sends goes to Car.", [(("car",), ["car insurance"], [])]),
    (
        "LinkedIn is Updates and Groupon is Offers.",
        [(("updates",), ["linkedin"], []), (("offers",), ["groupon"], [])],
    ),
    ("Mails vom Kinderarzt kommen in Gesundheit.", [(("gesundheit",), ["kinderarzt"], [])]),
    ("Alles von info@musikschule.de geht in Musik.", [(("musik",), ["info@musikschule.de"], [])]),
    (
        "Ich brauche Labels für Arbeit, Garten und Verein.",
        [(("arbeit",), [], []), (("garten",), [], []), (("verein",), [], [])],
    ),
    ("Newsletter von Ikea sollen zu Offers.", [(("offers",), ["ikea"], [])]),
    ("Steht Termin im Betreff, dann kommt es in Termine.", [(("termine",), [], ["termin"])]),
    ("Die Mails der Hausverwaltung kommen in Wohnung.", [(("wohnung",), ["hausverwaltung"], [])]),
    ("Tickets und Bordkarten gehören in Reisen.", [(("reisen",), [], [])]),
    ("Netflix und Spotify kommen in Abos.", [(("abos",), ["netflix", "spotify"], [])]),
    ("Kannst du mir beim Aufräumen helfen?", []),
    ("Was die Versicherung schickt, kommt in Insurance.", [(("insurance",), ["versicherung"], [])]),
    ("Mails von meinem Bruder Tom kommen in People.", [(("people",), ["tom"], [])]),
    ("Paketbenachrichtigungen von DHL kommen in Pakete.", [(("pakete",), ["dhl"], [])]),
)

# label name, the categories that are right
_LABELS = (
    ("House", "admin"),
    ("Kids sports", "admin people"),
    ("Shopping", "admin updates"),
    ("Travel", "admin updates"),
    ("Car", "admin"),
    ("Health", "admin"),
    ("Taxes", "admin"),
    ("Volunteering", "admin people"),
    ("Newsletters", "updates offers"),
    ("Family", "people"),
    ("Friends", "people"),
    ("Parcels", "updates"),
    ("Subscriptions", "admin updates"),
    ("Work", "admin"),
    ("Discounts", "offers"),
    ("Pets", "admin"),
    ("Haus", "admin"),
    ("Einkaufen", "admin updates"),
    ("Steuern", "admin"),
    ("Pakete", "updates"),
    ("Familie", "people"),
    ("Freunde", "people"),
    ("Gesundheit", "admin"),
    ("Rabatte", "offers"),
    ("Verein", "admin people"),
    ("Arbeit", "admin"),
    ("Urlaub", "admin updates"),
    ("Abos", "admin updates"),
)

# sender | subject | topic
_MAILS = """
Swim Club|Training times next term|Clubs and sport
Swim Club|Meet on Saturday, volunteers needed|Clubs and sport
Coach Lee|Swim kit order|Clubs and sport
Brisbane Swimming|Regional trials results|Clubs and sport
City Library|Your books are due|Library
City Library|Hold ready to collect|Library
City Library|New opening hours|Library
DHL|Your parcel arrives today|Parcels
AusPost|Parcel delivered|Parcels
DHL|Pickup code|Parcels
Toll|Delivery delayed|Parcels
Vet Clinic|Bella's vaccination is due|Pets
Vet Clinic|Bella's test results|Pets
PetShop|Your dog food order|Pets
J. Miller|Lawn mowing quote|Home
Council|Street works notice|Home
Bright Energy|Your bill for March|Home
Bright Energy|Meter reading|Home
City Water|Quarterly bill|Home
City Water|Payment received|Home
Dr Weber|Appointment reminder|Health
Dental Care|Check-up due|Health
Dr Weber|Blood test results|Health
Dental Care|Invoice|Health
Toyota Service|Your car is ready|Car
Toyota Service|Service due|Car
Road Authority|Registration renewal|Car
Road Authority|Licence expiry|Car
Tax Office|Notice of assessment|Taxes
H. Brown Accounting|Documents for your return|Taxes
Tax Office|Payment plan|Taxes
Turnverein|Trainingszeiten|Clubs and sport
Turnverein|Vereinsfest am Samstag|Clubs and sport
Trainer Jonas|Trikots|Clubs and sport
Stadtbücherei|Rückgabe fällig|Library
Stadtbücherei|Vormerkung liegt bereit|Library
DHL|Ihr Paket kommt heute|Parcels
Hermes|Paket zugestellt|Parcels
DPD|Abholcode|Parcels
Tierarztpraxis|Impfung für Bella fällig|Pets
Tierarztpraxis|Laborwerte|Pets
Fressnapf|Ihre Bestellung|Pets
Stadt Köln|Baustelle in Ihrer Straße|Home
Paul|Hello|none
Lena|Question|none
Anna|Re: Sunday|none
A. Kumar|Lost keys|none
Office|Note|none
Tom|Photos|none
"""


def _places_right(places: list[dict], expected: list[tuple]) -> bool:
    if len(places) != len(expected):
        return False
    for names, senders, words in expected:
        place = next((p for p in places if p["label"].lower().replace("&", "and") in names), None)
        if place is None:
            return False
        got = [email_own_words._bare(s) for s in place["senders"]] + place["values"]
        if len(got) != len(senders) or not all(any(a in b or b in a for b in got) for a in senders):
            return False
        if sorted(w.lower() for w in place["words"]) != sorted(words):
            return False
    return True


def _sentences(llm, name: str, cases: tuple) -> None:
    categories = email_taxonomy.defaults()
    right, started = 0, time.monotonic()
    for sentence, expected in cases:
        places = email_own_words._understand(llm, categories, sentence)
        if _places_right(places, expected):
            right += 1
        else:
            got = [(p["label"], p["senders"], p["values"], p["words"]) for p in places]
            print(f"  {sentence}\n    {got}")
    print(f"{name}: {right} of {len(cases)} ({time.monotonic() - started:.0f} s)")


def main() -> int:
    model = email_classifier.require_local_model("default", task="email_classify")
    if model is None:
        print("No model on this computer is set for sorting mail.")
        return 1
    llm = config.get_llm_provider(model, user_id="default")
    print(f"model: {model}")
    _sentences(llm, "sentences tuned on", TUNED)
    _sentences(llm, "unseen sentences", UNSEEN)

    words = {slug: word for word, slug in email_own_words._CATEGORY_WORDS.items()}
    right = 0
    for label, ok in _LABELS:
        got = words[email_own_words._category(llm, label)]
        right += got in ok.split()
        if got not in ok.split():
            print(f"  {label}: {got}")
    print(f"category of a new label: {right} of {len(_LABELS)}")

    right = 0
    mails = _MAILS.strip().splitlines()
    topics = {idea.key: idea.name for idea in email_label_ideas.IDEAS}
    for line in mails:
        sender, subject, topic = line.split("|")
        row = {"title": subject, "from_addr": "mail@example.org", "from_display": sender}
        got = topics.get(email_label_ideas._topic(llm, row), "none")
        right += got == topic
        if got != topic:
            print(f"  {sender}: {subject}: {got}")
    print(f"topic of a mail: {right} of {len(mails)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
