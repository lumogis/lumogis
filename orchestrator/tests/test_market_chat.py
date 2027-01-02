# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The sentence a price check starts with, and what Core answers at once (LUM-1211)."""

from __future__ import annotations

import time

import pytest
from services.market_chat import Request
from services.market_chat import TwoSites
from tests.market_memory_store import MarketMemoryStore
from tests.test_chat_voice_flag import captured  # noqa: F401 -- fixture
from tests.test_chat_voice_flag import client  # noqa: F401 -- fixture

import config
from services import market_chat
from services import market_searches

FB, EBAY, GUM = "facebook", "ebay", "gumtree"


@pytest.fixture
def store(monkeypatch):
    fake = MarketMemoryStore()
    monkeypatch.setitem(config._instances, "metadata_store", fake)
    monkeypatch.setattr(market_searches, "_asked", {})
    monkeypatch.setattr(market_searches, "_offered", {})
    return fake


@pytest.mark.parametrize(
    "said,site,words,price",
    [
        ("check prices for a DJI drone on Marketplace", FB, "DJI drone", None),
        ("look up the price of a Weber grill on eBay", EBAY, "Weber grill", None),
        ("compare prices for kayaks on Gumtree", GUM, "kayaks", None),
        ("get me the price of an iPhone 13 on fb marketplace", FB, "iPhone 13", None),
        ("find prices for a desk on the Facebook Marketplace", FB, "desk", None),
        ("what is a Vespa going for on Gumtree?", GUM, "Vespa", None),
        ("what’s a Vespa worth on eBay?", EBAY, "Vespa", None),
        ("what are road bikes selling for on eBay", EBAY, "road bikes", None),
        ("how much is a DJI Mini 3 on eBay?", EBAY, "DJI Mini 3", None),
        ("how much is a DJI Mini 3 going for on eBay?", EBAY, "DJI Mini 3", None),
        ("how much does a kayak cost on Gumtree", GUM, "kayak", None),
        ("what do camping chairs cost on Marketplace", FB, "camping chairs", None),
        ("search Gumtree for a kids bike under $100", GUM, "kids bike", 100),
        ("search Gumtree for a kids bike under 100", GUM, "kids bike", 100),
        ("search for a standing desk on eBay", EBAY, "standing desk", None),
        ("Hey Lumogis, can you find a sofa on Gumtree, please?", GUM, "sofa", None),
        ("prüfe die Preise für iPhone 13 bei eBay", EBAY, "iPhone 13", None),
        ("vergleiche Preise von Fahrrädern auf Gumtree", GUM, "Fahrrädern", None),
        ("schau nach Preisen für eine Drohne auf Marketplace", FB, "Drohne", None),
        ("was kostet eine DJI Drohne auf Marketplace?", FB, "DJI Drohne", None),
        ("was kosten Winterreifen auf eBay", EBAY, "Winterreifen", None),
        ("suche nach einem Fahrrad auf Marketplace", FB, "Fahrrad", None),
        ("such auf eBay nach Lego bis 100", EBAY, "Lego", 100),
        ("kannst du such auf eBay nach Lego unter 50 Euro", EBAY, "Lego", 50),
        ("find a bike on eBay under 1,500", EBAY, "bike", 1500),
        ("find a bike on eBay bis zu 1.500 €", EBAY, "bike", 1500),
        ("find a bike on eBay max 1500", EBAY, "bike", 1500),
        ("find a bike on eBay for less than 1.5k", EBAY, "bike", 1500),
        ("find a bike on eBay höchstens 99,50", EBAY, "bike", 99.5),
        ("find a bike up to AUD 300 on eBay", EBAY, "bike", 300),
        ("search eBay for lamp up to 1,500 dollars", EBAY, "lamp", 1500),
        # Names, not prices.
        ("search eBay for Nike Air Max 90", EBAY, "Nike Air Max 90", None),
        ("find Nike Air Max 90 on eBay", EBAY, "Nike Air Max 90", None),
        ("find iPhone 15 Pro Max on Marketplace", FB, "iPhone 15 Pro Max", None),
        ("search eBay for Under Armour shoes", EBAY, "Under Armour shoes", None),
        ("find Under Armour shoes on eBay", EBAY, "Under Armour shoes", None),
        ("find a bike under 100 on eBay", EBAY, "bike under 100", None),
        ("find me a DJI drone on Marketplace under $500", FB, "DJI drone", 500),
        ("Such mir ein Fahrrad auf Gumtree", GUM, "Fahrrad", None),
        ("Such mal nach einer DJI Drohne auf Marketplace", FB, "DJI Drohne", None),
        ("price check DJI drone marketplace", FB, "DJI drone", None),
        ("Price check for a DJI drone on Marketplace", FB, "DJI drone", None),
        ("What’s the price of a DJI drone on Marketplace?", FB, "DJI drone", None),
        ("Check Marketplace for a DJI drone", FB, "DJI drone", None),
        ("Check Facebook Marketplace for a DJI drone!", FB, "DJI drone", None),
        ("Check prices on Marketplace for a DJI drone", FB, "DJI drone", None),
        ("Check prices for a DJI drone on Marketplace, max $500", FB, "DJI drone", 500),
        ("Check prices for a DJI drone on Marketplace, max 500", FB, "DJI drone", 500),
        ("Check prices for a DJI drone on Marketplace, under $500.", FB, "DJI drone", 500),
        ("find a DJI drone on market place", FB, "DJI drone", None),
        ("find a DJI drone on Facebook Market Place", FB, "DJI drone", None),
        ("What do DJI drones go for on Marketplace?", FB, "DJI drones", None),
        ("Look for a DJI drone on Marketplace", FB, "DJI drone", None),
        ("Wie viel kostet eine DJI Drohne auf Marketplace?", FB, "DJI Drohne", None),
        ("Wieviel kostet eine DJI Drohne auf Marketplace?", FB, "DJI Drohne", None),
        ("Check mal die Preise für eine DJI Drohne auf Marketplace", FB, "DJI Drohne", None),
        ("Finde eine DJI Drohne auf Marketplace", FB, "DJI Drohne", None),
        ("find a bike on eBay under A$500", EBAY, "bike", 500),
        ("find a bike on eBay under AU$500", EBAY, "bike", 500),
        ("find Meindl boots on eBay", EBAY, "Meindl boots", None),
    ],
)
def test_the_sentence_is_read(said, site, words, price):
    assert market_chat.parse(said) == Request(site, words, price)


@pytest.mark.parametrize(
    "said",
    [
        "check prices for a drone",
        "iPhone 15 Pro Max on Marketplace",
        "find John Smith on Facebook",
        "such nach Anna auf Facebook",
        "search for it on eBay",
        "what's the price of milk",
        "I sold my bike on Marketplace",
        "find my messages on eBay",
        "search eBay for meine Rechnung",
        "Dear Sam, check prices for a drone on eBay. Regards, Kim",
        "check prices for a drone on eBay and send them to Kim",
        "find a bike on eBay under cheap",
        "find a bike on eBay under 0",
        "find a on eBay",
        "find !! on eBay",
        "find gumtree stickers on eBay",
        "find " + "x" * 81 + " on eBay",
        "find a bike on eBay" + " " * 300,
        "find the email about my bike on eBay",
        "find emails on eBay",
        "find out how much a drone costs on eBay",
        "search for how to sell on eBay",
        "find what I paid on eBay",
        "find someone on Marketplace",
        "find tips on eBay",
        "find the notes on Gumtree",
        "find our receipt on eBay",
        "search for they said on eBay",
        "find that bike on eBay",
        "find unsere Rechnung auf eBay",
        "suche meinem Vertrag auf eBay",
        "find the fees on eBay",
        "how much is the final value fee on eBay",
        "how much is shipping on eBay",
        "what does a listing cost on Gumtree",
        "how much is postage on eBay",
        "was kostet der Versand auf eBay",
        "was kosten die Gebühren auf eBay",
        "was kostet eine Anzeige auf Gumtree",
        "find me on Marketplace",
    ],
)
def test_anything_else_is_an_ordinary_turn(said):
    assert market_chat.parse(said) is None


def test_two_sites_are_asked_back():
    assert market_chat.parse("find a sofa on eBay and Gumtree") == TwoSites()
    assert market_chat.parse("find a sofa on eBay or on Marketplace") == TwoSites()


@pytest.mark.parametrize(
    "hostile",
    [
        "find " + "a on eBay and " * 20,
        "find " + " under 1" * 36 + " x",
        "please " * 42 + "x",
        "find x" + " ," * 140 + " please x",
        "how much is " + "going for on " * 21,
        "search eBay for " + "1,500" * 56,
        "find " + "1" * 290 + " on eBay x",
        "price check " + "on " * 96,
        "price check " + "a on eBay" * 32 + " x",
        "such mir mal " + "nach " * 56,
    ],
)
def test_parsing_hostile_text_is_quick(hostile):
    text = hostile[:300]
    started = time.perf_counter()
    for _ in range(100):
        market_chat.parse(text)
    assert time.perf_counter() - started < 1.0


# -- what Core answers at once -----------------------------------------------------------------

SAID = "check prices for a drone on eBay"


def _answer(**more):
    return market_chat.answer(
        "ann", SAID, **{"saved": True, "web_search": False, "has_files": False, **more}
    )


def test_a_file_or_an_ordinary_message_is_not_ours(store):
    assert _answer(has_files=True) is None
    assert market_chat.answer("ann", "hello", saved=True, web_search=False, has_files=False) is None


def test_a_temporary_chat_is_told_to_save(store):
    market_searches.seen("ann", [EBAY])
    assert _answer(saved=False).begin("x") == market_chat.NEEDS_SAVED_CHAT


def test_two_sites_answer(store):
    market_searches.seen("ann", [EBAY])
    reply = market_chat.answer(
        "ann", "find a sofa on eBay and Gumtree", saved=True, web_search=True, has_files=False
    )
    assert reply.text == market_chat.ONE_SITE


@pytest.mark.parametrize(
    "said",
    [
        "find a drone on eBay",
        "search eBay for a drone",
        "search for a drone on eBay",
        "look for a drone on eBay",
        "check eBay for a drone",
        "suche eine Drohne auf eBay",
        "such auf eBay nach Lego",
        "find a sofa on eBay and Gumtree",
    ],
)
def test_a_loose_request_is_ordinary_until_a_browser_has_asked(store, said):
    for saved in (True, False):
        flags = {"saved": saved, "web_search": False, "has_files": False}
        assert market_chat.answer("ann", said, **flags) is None
    market_searches.seen("ann", [EBAY])
    assert market_chat.answer("ann", said, **flags) is not None


@pytest.mark.parametrize(
    "said,ours",
    [("find a drone on eBay", False), (SAID, True)],
)
def test_the_cleaned_route_agrees_about_whose_turn_it_is(store, monkeypatch, said, ours):
    from types import SimpleNamespace

    from fastapi import HTTPException
    from models.api_v1 import CleanedQuestionRequest
    from routes.api_v1 import chat_cleaned

    monkeypatch.setattr(chat_cleaned, "get_user", lambda _: SimpleNamespace(user_id="ann"))
    # A second question field: a turn the route does not leave to Core is refused for it.
    body = CleanedQuestionRequest(model="x", question=said, question_message_id="y")
    if ours:
        assert chat_cleaned.prepare_cleaned_question(body, None).state == "core_command"
    else:
        with pytest.raises(HTTPException):
            chat_cleaned.prepare_cleaned_question(body, None)


# -- the privacy level -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "level,restriction,starts",
    [
        ("local_only", "inherit", False),
        ("allow_cloud", "local_only", False),
        ("allow_lookups", "local_only", False),
        ("allow_lookups", "inherit", True),
        ("allow_cleaned", "inherit", True),
        ("allow_cloud", "allow_lookups", True),
    ],
)
def test_a_search_needs_a_level_that_allows_lookups(store, monkeypatch, level, restriction, starts):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    store.level, store.restriction = level, restriction
    market_searches.seen("ann", [EBAY])
    reply = _answer()
    if starts:
        assert reply.request is not None
    else:
        assert (reply.request, reply.text) == (None, market_chat.LOCAL_ONLY)


def test_a_failing_privacy_check_starts_nothing(store, monkeypatch):
    def boom(*_):
        raise RuntimeError("no level")

    monkeypatch.setattr("services.privacy_mode.allows", boom)
    market_searches.seen("ann", [EBAY])
    assert _answer().text == market_chat.LOCAL_ONLY


def test_at_local_only_the_other_answers_stay_as_they_are(store):
    store.level = "local_only"
    loose = "find a drone on eBay"
    flags = {"saved": True, "web_search": False, "has_files": False}
    assert market_chat.answer("ann", loose, **flags) is None
    assert _answer(web_search=True) is None
    assert _answer().text == market_chat.LOCAL_ONLY  # not "connect your browser"
    assert _answer(saved=False).text == market_chat.NEEDS_SAVED_CHAT
    market_searches.seen("ann", [FB])
    assert _answer().text == market_chat.LOCAL_ONLY  # not "your browser isn't allowed"


# -- "Answer at home" ------------------------------------------------------------------------------


def _post(client, expect=200, **extra):  # noqa: F811
    body = {"model": "m", "stream": False, "messages": [{"role": "user", "content": SAID}]}
    r = client.post("/api/v1/chat/completions", json={**body, **extra})
    assert r.status_code == expect, r.text
    return r


def test_stay_home_makes_a_price_check_an_ordinary_turn(client, captured):  # noqa: F811
    assert _post(client).json()["message"]["content"] == market_chat.NEEDS_SAVED_CHAT
    assert captured == []
    assert _post(client, stay_home=True).json()["message"]["content"] == "answer"
    assert len(captured) == 1


@pytest.mark.parametrize("bad", ["yes", 1, "true", None])
def test_stay_home_is_a_strict_bool(client, captured, bad):  # noqa: F811
    _post(client, expect=422, stay_home=bad)


def test_two_browsers_do_not_hide_each_other(store, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(market_searches.time, "monotonic", lambda: clock[0])
    market_searches.seen("ann", [EBAY])
    market_searches.seen("ann", [FB])
    assert _answer().request is not None
    clock[0] += 100
    market_searches.seen("ann", [FB])
    clock[0] += 21
    assert _answer().text == market_chat.not_allowed(EBAY)


def test_not_connected_says_what_to_do_if_it_was_done(store):
    assert _answer().text.endswith(
        "If you have done that already, open Chrome or Edge on that computer and ask me again "
        "in a minute."
    )


def _turns(store, *parents):
    """Answers in one chat; each entry names its parent by index, or ``None``."""
    ids = []
    for parent in parents:
        above = None if parent is None else ids[parent]
        ids.append(store.add_answer("ann", "chat", parent=above))
    return ids


def _ask(said):
    return market_chat.answer("ann", said, saved=True, web_search=False, has_files=False)


@pytest.mark.parametrize("said", [SAID, "check prices for a kayak on eBay"])
def test_after_stop_on_a_running_search_it_is_just_stopping(store, said):
    market_searches.seen("ann", [EBAY])
    first, second = _turns(store, None, 0)
    _answer().begin(first)
    search_id = market_searches.take("ann", [EBAY])["id"]
    assert market_searches.stop("ann", search_id)
    assert _ask(said).begin(second) == market_chat.JUST_STOPPING
    assert store.rows[search_id]["message_id"] == first
    assert len(store.rows) == 1


def test_an_edited_question_ends_the_waiting_search_and_starts_the_new_one(store):
    market_searches.seen("ann", [EBAY])
    _, old, new = _turns(store, None, 0, 0)
    _answer().begin(old)
    said = _ask("check prices for a kayak on eBay").begin(new)
    assert said == market_chat.asking(Request(EBAY, "kayak"))
    assert store.answers[old]["content"] == market_chat.STOPPED_BEFORE
    assert [(r["words"], r["state"]) for r in store.rows.values()] == [
        ("drone", "finished"),
        ("kayak", "waiting"),
    ]


def test_an_edited_question_stops_the_running_search(store):
    market_searches.seen("ann", [EBAY])
    _, old, new = _turns(store, None, 0, 0)
    _answer().begin(old)
    search_id = market_searches.take("ann", [EBAY])["id"]
    said = _ask("check prices for a kayak on eBay").begin(new)
    assert said == market_chat.JUST_STOPPING
    assert store.rows[search_id]["stop_wanted"] is True


def test_the_same_question_edited_moves_the_search(store):
    market_searches.seen("ann", [EBAY])
    _, old, new = _turns(store, None, 0, 0)
    _answer().begin(old)
    assert _answer().begin(new) == market_chat.asking(Request(EBAY, "drone"))
    assert store.answers[old]["content"] == market_chat.MOVED


def test_a_later_question_of_the_same_chat_leaves_the_search(store):
    market_searches.seen("ann", [EBAY])
    first, second = _turns(store, None, 0)
    _answer().begin(first)
    assert _ask("check prices for a kayak on eBay").begin(second).startswith("I'm still")
    assert next(iter(store.rows.values()))["state"] == "waiting"


def test_coded_characters_in_the_words_are_shown_as_typed(store):
    said = market_chat.asking(Request(EBAY, "x&#8238;y"))
    assert '"x\\&#8238;y"' in said
    search = {"site": EBAY, "words": "a&amp;b", "title": "c&d", "same_chat": False}
    refused = market_chat._still_checking(search)
    assert "a\\&amp;b" in refused and "c\\&d" in refused

    assert _answer(web_search=True) is None
    assert _answer().text == market_chat.NOT_CONNECTED


def test_another_members_browser_does_not_count(store):
    market_searches.seen("bo", [EBAY])
    assert _answer().text == market_chat.NOT_CONNECTED


@pytest.mark.parametrize("age,fresh", [(120, True), (121, False)])
def test_presence_lasts_two_minutes(store, monkeypatch, age, fresh):
    clock = [1000.0]
    monkeypatch.setattr(market_searches.time, "monotonic", lambda: clock[0])
    market_searches.seen("ann", [EBAY])
    clock[0] += age
    reply = _answer(web_search=True)
    assert (reply.request is not None) is fresh
    if not fresh:
        assert reply.text == market_chat.NOT_ANSWERING


def test_a_site_the_browser_may_not_search(store):
    market_searches.seen("ann", [FB])
    assert _answer().text == market_chat.not_allowed(EBAY)


def test_the_search_is_created_for_the_answer(store):
    market_searches.seen("ann", [EBAY])
    answer_id = store.add_answer("ann")
    said = _answer().begin(answer_id)
    assert said == market_chat.asking(Request(EBAY, "drone"))
    (row,) = store.rows.values()
    assert (row["user_id"], row["message_id"], row["state"]) == ("ann", answer_id, "waiting")


def test_the_same_search_moves_to_the_newer_answer(store):
    market_searches.seen("ann", [EBAY])
    first, second = store.add_answer("ann"), store.add_answer("ann")
    _answer().begin(first)
    said = market_chat.answer(
        "ann", "find DRONE on eBay", saved=True, web_search=False, has_files=False
    ).begin(second)
    assert said.startswith("I'm asking the browser")
    (row,) = store.rows.values()
    assert row["message_id"] == second
    assert store.answers[first]["content"] == market_chat.MOVED


def test_another_search_is_refused_naming_the_other_chat(store):
    market_searches.seen("ann", [EBAY])
    first, second = store.add_answer("ann"), store.add_answer("ann")
    _answer().begin(first)
    store.titles[store.answers[first]["conversation_id"]] = "Flying *things*"
    other = market_chat.answer(
        "ann", "find a kayak on eBay", saved=True, web_search=False, has_files=False
    )
    assert other.begin(second) == (
        'I\'m still checking prices for "drone" on eBay in the chat "Flying \\*things\\*". '
        "Stop that one first, or wait for its answer."
    )
    assert len(store.rows) == 1


def test_a_failing_store_says_nothing_was_started(store, monkeypatch):
    market_searches.seen("ann", [EBAY])
    reply = _answer()

    def boom(*_):
        raise RuntimeError("database gone")

    monkeypatch.setattr(store, "fetch_all", boom)
    assert reply.begin(store.add_answer("ann")) == market_chat.WENT_WRONG


def test_a_suggested_price_check_is_dropped():
    from services.chat_followups import clean_suggestions

    items = ["Check prices for a drone on eBay", "How do drones fly?"]
    assert clean_suggestions(items, "drones?") == ["How do drones fly?"]


# -- a question replaced by an edit or Regenerate -------------------------------------------------


@pytest.fixture
def replace(client, captured, store, monkeypatch):  # noqa: F811
    """A chat turn that replaces a question; the new answer hangs under ``parent``."""
    import uuid

    import routes.api_v1.chat as v1_chat
    from services.conversations import TurnIds

    new: list[str] = []

    def post(said, parent, **extra):
        def begin(**kw):
            new.append(store.add_answer("default", "chat", parent=parent))
            return TurnIds(kw["user_message_id"], new[-1])

        monkeypatch.setattr(v1_chat, "begin_turn", begin)
        monkeypatch.setattr(v1_chat, "finish_turn", lambda **kw: None)
        ids = {
            name: str(uuid.uuid4())
            for name in (
                "conversation_id",
                "user_message_id",
                "after_message_id",
                "replaces_message_id",
            )
        }
        _post(client, stream=True, messages=[{"role": "user", "content": said}], **ids, **extra)
        return new[-1]

    return post


def _price_chat(store, running=False):
    """An earlier answer and, under it, the answer of a price check."""
    market_searches.seen("default", [EBAY])
    earlier = store.add_answer("default", "chat")
    priced = store.add_answer("default", "chat", parent=earlier)
    market_chat.answer("default", SAID, saved=True, web_search=False, has_files=False).begin(priced)
    if running:
        market_searches.take("default", [EBAY])
    (row,) = store.rows.values()
    return earlier, priced, row


@pytest.mark.parametrize(
    "said,extra",
    [
        ("how do drones fly?", {}),
        (SAID, {"stay_home": True}),
        ("check prices for a drone on eBay and Gumtree", {}),
    ],
)
def test_replacing_the_price_question_ends_the_waiting_search(replace, store, said, extra):
    earlier, priced, _ = _price_chat(store)
    replace(said, earlier, **extra)
    (row,) = store.rows.values()
    assert row["state"] == "finished"
    assert store.answers[priced]["content"] == market_chat.STOPPED_BEFORE


def test_replacing_an_earlier_question_stops_the_running_search(replace, store):
    _price_chat(store, running=True)
    replace("how do drones fly?", None)
    (row,) = store.rows.values()
    assert row["stop_wanted"] is True


def test_replacing_a_later_question_leaves_the_search(replace, store):
    _, priced, _ = _price_chat(store)
    replace("how do drones fly?", priced)
    (row,) = store.rows.values()
    assert (row["state"], row["stop_wanted"]) == ("waiting", False)


def test_regenerate_of_the_price_question_moves_the_running_search(replace, store):
    earlier, _, before = _price_chat(store, running=True)
    answer_id = replace(SAID, earlier)
    (row,) = store.rows.values()
    assert (row["id"], row["message_id"], row["stop_wanted"]) == (before["id"], answer_id, False)


def test_stopping_a_replaced_search_never_fails_the_turn(store, monkeypatch, caplog):
    def boom(*_):
        raise RuntimeError("secret words")

    monkeypatch.setattr(store, "fetch_one", boom)
    market_searches.stop_replaced("ann", "x")
    assert "RuntimeError" in caplog.text and "secret words" not in caplog.text
