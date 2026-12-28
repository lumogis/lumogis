# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Names the duplicate search must ask about, names it must not, and a made-up household.

Data only. Extend these lists first when the rule asks too much or misses a pair.
Each pair is ``(name_a, name_b, kind_a, kind_b)``.
"""


def _pairs(kind, *names):
    return [(a, b, kind, kind) for a, b in names]


SAME = [
    *_pairs(
        "PERSON",
        ("Dr. Meier", "Meier"),
        ("Dr. Meier", "Dr Meier"),
        ("Sara Lind", "Sarah Lind"),
        ("Meier", "Meyer"),
        ("Meier", "Maier"),
        ("Philip Hale", "Phillip Hale"),
        ("Lind, Sara", "Sara Lind"),
        ("Hale Tom", "Tom Hale"),
        ("Tom A. Hale", "Tom Hale"),
        ("Søren Lind", "Soren Lind"),
        ("Łukasz Hale", "Lukasz Hale"),
        ("Jürgen Müller", "Juergen Muller"),
        ("Jörg Köhl", "Joerg Kohl"),
        ("Tom O'Hale", "Tom OHale"),
        ("Ben Hendricks", "Ben Hendriks"),
        ("Ana Kowalski", "Ana Kowalsky"),
        ("田中 ひろ", "ひろ 田中"),
    ),
    *_pairs(
        "ORG",
        ("Hale Plumbing", "Hale Plumbing Ltd"),
        ("Hale Plumbing", "Hale Plumbing Pty Ltd"),
        ("Muster e.V.", "Muster eV"),
        ("Northside Insurance", "Northside Insurnace"),
    ),
    *_pairs(
        "PROJECT",
        ("HomeAssistant", "Home Assistant"),
        ("Kitchen renovation", "Kitchen renovaton"),
        ("Summer holiday", "holiday, summer"),
    ),
    *_pairs("CONCEPT", ("Home-insurance", "home insurance"), ("Vaccinations", "Vacinations")),
    ("Meier Pharmacy", "Meier Pharmacy", "PERSON", "ORG"),
]

DIFFERENT = [
    *_pairs(
        "PERSON",
        ("Anna", "Anne"),
        ("Paul", "Paula"),
        ("Paul Smith", "Paula Smith"),
        ("Maria", "Mario"),
        ("Ben", "Bea"),
        ("Christian", "Christina"),
        ("Christian Hale", "Christina Hale"),
        ("Jan", "Jana"),
        ("Marie", "Maria"),
        ("Kate", "Katie"),
        ("Anna Berger", "Ben Berger"),
        ("Herr Meier", "Frau Meier"),
        ("A. Meier", "B. Meier"),
        ("Hale, Christian", "Hale, Christina"),
        ("Smith, Daniel", "Smith, Daniela"),
        ("Smith, Julia", "Smith, Julian"),
        ("Tom Hale", "Tom Hall"),
        ("Dr.", "Dr Who"),
        ("राम", "रमा"),
        ("", ""),
        ("...", "???"),
    ),
    *_pairs(
        "ORG",
        ("Hale GmbH", "Hale Ltd"),
        ("Riverside School", "Riverside Pool"),
        ("Hale Plumbing", "Hale Planning"),
    ),
    *_pairs(
        "PROJECT",
        ("Tax return 2025", "Tax return 2026"),
        ("Room 12", "Room 21"),
        ("Room 1 2", "Room 12"),
        ("Flat 1 floor 2", "Flat 2 floor 1"),
        ("Oma's 80th birthday", "Oma's 90th birthday"),
    ),
    *_pairs(
        "CONCEPT",
        ("C", "C++"),
        ("C", "C#"),
        ("C++", "C#"),
        ("heating", "hearing"),
        ("water", "waiter"),
        ("contract", "contact"),
        ("house", "horse"),
        ("plant", "plane"),
        ("window", "widow"),
        ("course", "curse"),
        ("tablet", "table"),
        ("dinner", "diner"),
        ("desert", "dessert"),
        ("School fees", "School bees"),
        ("2025", "2026"),
        ("はし", "ばし"),
    ),
    ("Meier Pharmacy", "Meier Pharmacies", "PERSON", "ORG"),
    ("Dr. Meier", "Meier", "PERSON", "ORG"),
]


def _entries(kind, *names):
    return [(name, kind, list(aliases), False) for name, *aliases in names]


# (name, kind, other names, staged)
ANNA = [
    *_entries(
        "PERSON",
        ("Dr. Meier", "Meier"),
        ("Dr Meier",),
        ("Mia Berger", "Mia"),
        ("Ben Berger", "Ben"),
        ("Anna Berger",),
        ("Oma Ruth", "Ruth Berger"),
        ("Tom Hale",),
        ("Sara Lind",),
        ("Sarah Lind",),
        ("Mrs. Okafor",),
        ("Coach Daniel",),
    ),
    *_entries(
        "ORG",
        ("Riverside School", "Riverside Primary"),
        ("City Health Clinic",),
        ("Hale Plumbing", "Hale Plumbing Pty Ltd"),
        ("Hale Plumbing Ltd",),
        ("Northside Insurance",),
        ("Greenway Council",),
        ("Swim Club",),
        ("Sunny Solar",),
        ("Old gym",),
    ),
    *_entries(
        "PROJECT",
        ("Kitchen renovation", "Kitchen"),
        ("Summer holiday Tasmania", "Tasmania trip"),
        ("Solar panels",),
        ("Oma's 80th birthday",),
    ),
    *_entries(
        "CONCEPT",
        ("Asthma",),
        ("Building permit",),
        ("Home insurance",),
        ("School fees",),
        ("Warranty",),
    ),
    ("Tax thing", "CONCEPT", [], True),
    ("Mr. D", "PERSON", [], True),
]
BEN = [
    *_entries("ORG", ("Sunny Solar",), ("Greenway Council",)),
    *_entries("PROJECT", ("Bike workshop",)),
    *_entries("PERSON", ("Leo Park",), ("Mia Berger", "Mia"), ("Coach Daniel",)),
]

ANNA_REAL_PAIRS = [
    ("Dr Meier", "Dr. Meier"),
    ("Hale Plumbing", "Hale Plumbing Ltd"),
    ("Sara Lind", "Sarah Lind"),
]
