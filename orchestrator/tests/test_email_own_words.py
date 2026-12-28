# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""services/email_own_words.py: what one sentence turns into.

The model is a script: per question a fixed answer, chosen as a real small model could
give it, also a wrong one. It fails as a real provider does, by raising. Who has written
to the user is a fixed list; the database side is in
``integration/test_email_own_words_live.py``.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from tests.test_email_classifier import _models
from tests.test_email_taxonomy import FakeStore

import config
from services import email_classifier
from services import email_own_words as own
from services import local_llm_task


class _Model:
    """``places``, ``senders`` (or ``{folder: answer}``), ``words``, ``category``."""

    def __init__(self):
        self.places = self.senders = self.words = "NONE"
        self.category = "Admin"
        self.asked: list[tuple[str, str]] = []

    def chat(self, messages, *, system, **kw):
        assert kw["temperature"] == 0
        said = messages[-1]["content"]
        kind = next(
            k
            for k, start in (
                ("places", own._PLACES[0]),
                ("senders", own._SENDERS[0]),
                ("words", own._WORDS[0]),
                ("category", own._CATEGORY),
            )
            if system == start
        )
        self.asked.append((kind, said))
        answer = getattr(self, kind)
        if isinstance(answer, dict):
            answer = answer.get(said.rsplit("Folder: ", 1)[-1], "NONE")
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(text=answer)

    def kinds(self):
        return [kind for kind, _said in self.asked]


def _who(address, name, mails=1, day=1):
    return {"from_addr": address, "name": name, "mails": mails, "latest": datetime(2026, 1, day)}


_KNOWN = [
    _who("office@greenhill-school.example", "Greenhill School", 4),
    _who("news@greenhill-school.example", "Greenhill News", 2, day=2),
    _who("anna.berger@gmail.com", "Anna Berger", 3),
    _who("anna.k@gmail.com", "Anna Krüger", 7),
    _who("post@buecherei.example", "Stadtbücherei Köln"),
]


@pytest.fixture(autouse=True)
def store(monkeypatch):
    s = FakeStore()
    monkeypatch.setitem(config._instances, "metadata_store", s)
    monkeypatch.setattr(own, "_correspondents", lambda user_id: _KNOWN)
    config.invalidate_email_taxonomy_cache()
    yield s
    config.invalidate_email_taxonomy_cache()


@pytest.fixture
def model(monkeypatch):
    m = _Model()
    monkeypatch.setattr(email_classifier, "require_local_model", lambda *a, **k: "llama")
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: m)
    return m


def _read(sentence):
    return own.read("u1", sentence)


def _one(sentence):
    [place] = _read(sentence)["places"]
    return place


def _said(place):
    return [s["said"] for s in place["senders"]]


# ---- what a sentence becomes ----------------------------------------------


@pytest.mark.parametrize(
    "sentence,value,kind",
    [
        ("Mail from office@greenhill-school.example goes to School.", None, "sender"),
        ("Alles von greenhill-school.de kommt in Schule.", "greenhill-school.de", "domain"),
    ],
)
def test_an_address_or_domain_is_taken_as_written_and_nobody_is_asked_about(
    model, sentence, value, kind
):
    model.places = "School" if "School" in sentence else "Schule"

    place = _one(sentence)

    value = value or "office@greenhill-school.example"
    mails = 4 if kind == "sender" else 0
    assert place["values"] == [{"kind": kind, "value": value, "name": "", "mails": mails}]
    assert (place["slug"], place["label"], place["parent"], place["on"]) == (
        "school",
        "School",
        "admin",
        True,
    )
    assert (place["senders"], place["about"], model.kinds()) == ([], "", ["places"])


@pytest.mark.parametrize(
    "sentence,places,senders,said",
    [
        ("Everything from Greenhill School goes into School.", "School", "Greenhill School", None),
        ("Alles von der Greenhill School kommt in Schule.", "Schule", "der Greenhill School", None),
    ],
)
def test_a_name_that_known_senders_have_is_offered(model, sentence, places, senders, said):
    model.places, model.senders = places, senders

    place = _one(sentence)

    assert _said(place) == ["Greenhill School"]
    assert place["senders"][0]["picks"] == [
        {
            "kind": "domain",
            "value": "greenhill-school.example",
            "name": "Greenhill News",
            "mails": 6,
        }
    ]
    assert place["about"] == ""


@pytest.mark.parametrize(
    "sentence,places,senders,about",
    [
        (
            "Bills from the energy company go under House.",
            "House",
            "the energy company",
            "Bills from the energy company",
        ),
        (
            "Rechnungen vom Stromanbieter gehören zu Haus.",
            "Haus",
            "Stromanbieter",
            "Rechnungen vom Stromanbieter",
        ),
    ],
)
def test_a_name_nobody_known_has_is_a_question_with_a_description(
    model, sentence, places, senders, about
):
    model.places, model.senders, model.category = places, senders, "Admin."

    place = _one(sentence)

    assert [s["picks"] for s in place["senders"]] == [[]]
    assert (place["slug"], place["parent"], place["about"]) == (None, "admin", about)


@pytest.mark.parametrize(
    "sentence,places,words,found",
    [
        (
            "If the subject says invoice or receipt, put it in Bills and finance.",
            "Bills, finance",
            "invoice, receipt",
            ["invoice", "receipt"],
        ),
        (
            "Wenn im Betreff Mahnung steht, dann in Rechnungen.",
            "Rechnungen",
            "Mahnung",
            ["Mahnung"],
        ),
    ],
)
def test_subject_words_and_no_from_means_nobody_is_asked_about(
    model, sentence, places, words, found
):
    model.places, model.words = places, words

    place = _one(sentence)

    assert (place["slug"], place["label"]) == ("bills_finance", "Bills & finance")
    assert (place["words"], place["senders"], place["about"]) == (found, [], "")
    assert model.kinds() == ["places", "words"]


@pytest.mark.parametrize(
    "sentence,places,senders,words",
    [
        (
            "Mail from Greenhill School with the word trip in the subject goes to School.",
            "School",
            "Greenhill School",
            "trip",
        ),
        (
            "Mails von der Greenhill School mit Ausflug im Betreff kommen in Schule.",
            "Schule",
            "Greenhill School",
            "Ausflug",
        ),
    ],
)
def test_sender_and_words_are_both_kept(model, sentence, places, senders, words):
    model.places, model.senders, model.words = places, senders, words

    place = _one(sentence)

    assert (_said(place), place["words"]) == (["Greenhill School"], [words])


@pytest.mark.parametrize(
    "sentence,places,about",
    [
        (
            "Put everything about our holiday bookings into Travel.",
            "Travel",
            "everything about our holiday bookings",
        ),
        (
            "Alles rund um unsere Urlaubsbuchungen kommt in Reisen.",
            "Reisen",
            "Alles rund um unsere Urlaubsbuchungen",
        ),
        ("Make a label Garden.", "Garden", ""),
        ("Ich möchte ein Label Garten.", "Garten", ""),
    ],
)
def test_what_it_is_about_is_the_description_and_a_bare_name_has_none(
    model, sentence, places, about
):
    model.places = places

    place = _one(sentence)

    assert (place["label"], place["about"]) == (places, about)


@pytest.mark.parametrize(
    "sentence", ["Delete everything old.", "Ich finde mein Postfach unübersichtlich."]
)
def test_no_place_named_is_not_understood_and_nothing_else_is_asked(model, sentence):
    assert _read(sentence) == {"places": [], "note": None}
    assert model.kinds() == ["places"]


@pytest.mark.parametrize(
    "sentence",
    [
        "Everything into Travel except invoices.",
        "Alles in Reisen, aber nicht die Rechnungen.",
        "Alles außer Werbung kommt in Reisen.",
        "All in Travel but not adverts.",
    ],
)
def test_an_exception_is_noted(model, sentence):
    model.places = "Travel" if "Travel" in sentence else "Reisen"

    assert _read(sentence)["note"] == "exception"


# ---- only what the user wrote ---------------------------------------------


def test_an_invented_place_sender_or_word_is_dropped(model):
    model.places = "School, Finance"
    model.senders = "Greenhill School, Bright Energy"
    model.words = "subject, urgent"

    place = _one("Everything from Greenhill School with this subject goes to School.")

    assert place["label"] == "School"
    assert _said(place) == ["Greenhill School"]
    assert place["words"] == ["subject"]


def test_a_place_is_a_whole_word_and_the_one_it_goes_to(model):
    """ "car" is also inside "car insurance"; the place is the one after "to"."""
    model.places = "Pets, Car"
    model.senders = {"pets": "the vet", "car": "car insurance"}

    pets, car = _read(
        "Mail from the vet should go to Pets and everything from the car insurance goes to Car."
    )["places"]

    assert (_said(pets), _said(car)) == (["vet"], ["car insurance"])
    asked = [said for kind, said in model.asked if kind == "senders"]
    assert "car insurance goes to Car\nFolder: car" in asked[-1]

    # Taking the first "car" would leave nothing in front of the place to ask about.
    _pets, car = _read("Mail from the vet goes to Pets, car insurance goes to Car.")["places"]
    assert _said(car) == ["car insurance"]

    model.places = "Car"
    assert _read("Scary cargo gets sorted.")["places"] == []


def test_several_places_and_those_only_named(model):
    model.places = "School, House, Travel"

    places = _read("Make labels for School, House and Travel.")["places"]

    assert [(p["slug"], p["label"], p["about"]) for p in places] == [
        ("school", "School", ""),
        (None, "House", ""),
        (None, "Travel", ""),
    ]
    assert "senders" not in model.kinds()


def test_a_place_named_first_gets_what_follows_it(model):
    model.places = "Schule, Haus"
    school, house = _read("In Schule kommt alles von schule.de, in Haus alles von strom.de")[
        "places"
    ]
    assert [v["value"] for v in school["values"]] == ["schule.de"]
    assert [v["value"] for v in house["values"]] == ["strom.de"]

    model.places, model.words = "Bills, Fun", "invoice, party"
    bills, fun = _read(
        "Put in Bills everything with the word invoice and in Fun everything with the word party"
    )["places"]
    assert (bills["words"], fun["words"]) == (["invoice"], ["party"])

    model.places, model.words = "Garten, Hund", "NONE"
    model.senders = {"garten": "Gärtner", "hund": "Tierarzt"}
    garden, dog = _read("In Garten kommt alles vom Gärtner und in Hund alles vom Tierarzt")[
        "places"
    ]
    assert (_said(garden), _said(dog)) == (["Gärtner"], ["Tierarzt"])
    assert (garden["about"], dog["about"]) == ("kommt alles vom Gärtner", "alles vom Tierarzt")


@pytest.mark.parametrize(
    "sentence,place,about",
    [
        ("Mail about my car should be filed under Car", "Car", "Mail about my car"),
        (
            "Everything about the garden goes in a label Garden",
            "Garden",
            "Everything about the garden",
        ),
        (
            "Alle Mails über den Umbau bitte ins Label Umbau verschieben",
            "Umbau",
            "Alle Mails über den Umbau bitte verschieben",
        ),
    ],
)
def test_the_description_keeps_the_word_that_matters(model, sentence, place, about):
    model.places = place

    found = _one(sentence)

    assert (found["label"], found["about"]) == (place, about)


def test_a_sender_called_like_the_place_is_still_the_sender(model):
    model.places, model.senders = "School", "the school"

    place = _one("Everything from the school goes into School")

    assert _said(place) == ["school"]


@pytest.mark.parametrize(
    "sentence,answer,slug",
    [
        ("Put it into Insurance and renewals.", "Insurance, renewals", "insurance_renewal"),
        ("Alles kommt in Versicherung.", "Versicherung", "insurance_renewal"),
        ("Das kommt in Werbung.", "Werbung", "promotional_bulk"),
        ("Das kommt in Personen.", "Personen", "family_personal"),
    ],
)
def test_existing_names_come_first(model, sentence, answer, slug):
    model.places = answer

    place = _one(sentence)

    assert place["slug"] == slug
    assert "category" not in model.kinds()


def test_a_switched_off_label_is_named_and_shown_as_off(model, store):
    store.tax[("u1", "school")] = {"label": "School", "enabled": False, "sort": 0}
    model.places = "School"

    place = _one("Into School.")

    assert (place["slug"], place["on"]) == ("school", False)


# ---- who has written ------------------------------------------------------


@pytest.mark.parametrize(
    "phrase,values",
    [
        ("Greenhill School", ["greenhill-school.example"]),
        ("Anna", ["anna.k@gmail.com", "anna.berger@gmail.com"]),  # most mail first
        ("Anna Krüger", ["anna.k@gmail.com"]),
        ("Stadtbücherei", ["buecherei.example"]),
        ("hill", []),  # a word start only
        ("energy company", []),
        ("an", []),  # too short to find anybody
    ],
)
def test_a_phrase_is_matched_to_who_has_written(phrase, values):
    picks = own._find(_KNOWN, phrase)

    assert [p["value"] for p in picks] == values
    assert all(p["kind"] == ("sender" if "@" in p["value"] else "domain") for p in picks)


# ---- no model -------------------------------------------------------------


def _refused(sentence="Into School."):
    with pytest.raises(HTTPException) as exc:
        _read(sentence)
    return exc.value.status_code, exc.value.detail["code"]


def test_with_only_a_cloud_model_nothing_is_asked(monkeypatch):
    """The real guard, with a cloud model in the place of the on-box one."""
    cloud = {"adapter": "anthropic", "model": "claude", "api_key_env": "ANTHROPIC_API_KEY"}
    _models(monkeypatch, {"llama": cloud}, {"email_classify": ["llama"]})
    called = []
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: called.append(1))

    assert _refused() == (503, "no_local_model")
    assert called == []


def test_a_sentence_given_up_stops_asking_and_frees_the_model(model, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(local_llm_task, "_LLM_TASK_SLOTS", slots)
    monkeypatch.setattr(own, "_DEADLINE_SECONDS", 0.05)
    model.places = "Garden"  # a new label, so a category question would follow
    chat = model.chat

    def slow(*a, **k):
        time.sleep(0.2)
        return chat(*a, **k)

    monkeypatch.setattr(model, "chat", slow)

    assert _refused("Make a label Garden.") == (503, "model_busy")

    assert slots.acquire(timeout=5)
    assert model.kinds() == ["places"]


def test_a_model_that_fails_is_slow_or_has_no_room_is_busy(model, monkeypatch):
    model.places = RuntimeError("down")
    assert _refused() == (503, "model_busy")

    release = threading.Event()
    monkeypatch.setattr(own, "_DEADLINE_SECONDS", 0.01)
    monkeypatch.setattr(own, "_understand", lambda *a: release.wait(5))
    assert _refused() == (503, "model_busy")
    release.set()

    monkeypatch.setattr(local_llm_task, "submit_bounded", lambda *a, **k: None)
    assert _refused() == (503, "model_busy")
