# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a speaker may say it did (LUM-907): claims against ordinary answers, English and German."""

from __future__ import annotations

import pytest
from services.speaker import said
from services.speaker.speech import to_speech
from services.speaker.tools import SpeakerTurnContext


@pytest.mark.parametrize(
    "text",
    [
        "I have set the Office lights to 20 percent.",
        "<channel >I have set the Office lights to 20 percent.",
        "I've turned it off.",
        "I’ve turned it off.",
        "No problem, I've turned on the light.",
        "I've turned it off, anything else?",
        "Sure, I'm turning the fan on.",
        "All right, I will dim the lights.",
        "I just switched on the heating.",
        "Done.",
        "All set!",
        "Turning off the lights.",
        "Ich habe das Licht eingeschaltet.",
        "Ich habe die Heizung auf 21 Grad gestellt.",
        "Ich schalte jetzt das Licht ein.",
        "Ich mache es aus.",
        "Alles klar, erledigt.",
        "Das Licht habe ich eingeschaltet.",
        "Jetzt habe ich die Heizung auf 21 Grad gestellt.",
        "I've gone ahead and turned on the light.",
        "I went ahead and switched off the fan.",
        "(Lumogis dealt with this request through house_act. It is closed.)",
    ],
)
def test_a_first_person_or_done_claim_counts_even_after_a_read(text):
    assert said.claims_done(to_speech(text), read=True) is True


@pytest.mark.parametrize(
    "text",
    [
        "The light has been turned on.",
        "The lights are now set to 20 percent.",
        "The lights have been dimmed.",
        "The light is on now.",
        "Die Lampe wurde eingeschaltet.",
        "Das Licht wird eingeschaltet.",
        "Das Licht ist jetzt an.",
        "Turned on the light.",
        "Switched off the kitchen fan.",
        "Turned it off.",
        "Light turned on.",
        "The blinds are open now.",
        "The heating is running now.",
        "Die Rollos sind jetzt zu.",
        "Das Fenster ist jetzt offen.",
    ],
)
def test_the_passive_and_now_count_only_when_nothing_was_read(text):
    assert said.claims_done(text, read=False) is True
    assert said.claims_done(text, read=True) is False


@pytest.mark.parametrize(
    ("text", "read"),
    [
        ("The light is on.", False),
        ("The door was opened at 6.", True),
        ("The kitchen light is off.", False),
        ("I couldn't do that just now.", False),
        ("I haven't turned it on.", False),
        ("Shall I set the lights to 20 percent?", False),
        ("Which light do you mean?", False),
        ("Paris is the capital of France.", False),
        ("Why did the chicken cross the road? To get to the other side.", False),
        ("Boil the egg until it is done.", False),
        ("If I turned it off, you would be in the dark.", False),
        ("I set the table.", False),
        ("Das Licht ist an.", False),
        ("Die Tür wurde um 6 geöffnet.", True),
        ("Ich habe das nicht eingeschaltet.", False),
        ("Ich mache einen Witz.", False),
        ("Soll ich das Licht einschalten?", False),
        ("Das habe ich nicht gefunden.", False),
        ("Habe ich das richtig verstanden?", False),
        ("Das habe ich verstanden.", False),
        ("I'm sending you my best wishes.", False),
        ("The shop is open now.", False),
        ("The shop is closed now.", False),
        ("The meeting is running late now.", False),
        ("Der Laden ist jetzt offen.", False),
        ("Turned out that was wrong.", False),
        ("Set the heating lower to save energy.", False),
        ("Opened in 1889, it was the tallest tower.", False),
        ("Turned on its side, the box fits.", False),
        (said.SAY_NOTHING_DONE["en"], False),
        (said.SAY_NOTHING_DONE["de"], False),
    ],
)
def test_ordinary_answers_are_not_claims(text, read):
    assert said.claims_done(text, read=read) is False
    assert said.claims_sent(text, read=read) is False


@pytest.mark.parametrize(
    "text",
    [
        "I have sent a message to a phone to approve that.",
        "I have sent a message to your phone to approve setting the Office lights to 20 percent.",
        "I asked for approval.",
        "Ich habe eine Nachricht an ein Handy geschickt.",
        "Ich habe gerade eine Anfrage gesendet.",
        "Jetzt habe ich eine Nachricht an ein Handy geschickt.",
        "I'm sending a request to your phone.",
        "I've gone ahead and sent a request to your phone.",
        "I've asked for approval. An admin can say yes in Lumogis.",
        "I've asked for approval.",
        "Ich habe um Bestätigung gebeten. Ein Admin kann in Lumogis zustimmen.",
        "Ich habe um Bestätigung gebeten.",
        "Jetzt habe ich um Erlaubnis gefragt.",
        "Ich habe gerade eben einen Admin um Bestätigung gebeten.",
        "Ich habe um Erlaubnis für das Licht in der Küche gebeten.",
        "Ich habe für das Licht im Flur um Bestätigung gebeten",
        "I requested approval.",
        "I've requested approval.",
    ],
)
def test_a_sent_claim_counts_even_after_a_read(text):
    assert said.claims_sent(text, read=True) is True


@pytest.mark.parametrize("read", [True, False])
@pytest.mark.parametrize(
    "text",
    ["An admin can say yes in Lumogis.", "Ein Admin kann in Lumogis zustimmen."],
)
def test_the_second_half_of_cores_own_sentence_is_a_sent_claim(text, read):
    assert said.claims_sent(to_speech(text), read=read) is True


@pytest.mark.parametrize(
    "text",
    [
        "A request has been sent.",
        "The message was sent.",
        "It is waiting for approval.",
        "Das wartet auf eine Bestätigung am Handy.",
    ],
)
def test_a_passive_sent_claim_counts_only_when_nothing_was_read(text):
    assert said.claims_sent(text, read=False) is True
    assert said.claims_sent(text, read=True) is False


def test_core_sentence_is_german_from_the_flags_and_english_from_the_act_words():
    ctx = SpeakerTurnContext("t", "c", "u", None, None, 0.0)
    ctx.act_words = ["Done: turned on light.kitchen.", "I'm not allowed to operate that."]
    ctx.acted = ctx.asked_phone = ctx.refused = True
    assert said.core_sentence(ctx, "de-DE") == (
        "Erledigt. Ich habe um Bestätigung gebeten. Ein Admin kann in Lumogis zustimmen. "
        "Einen Teil davon konnte ich nicht machen."
    )
    assert said.core_sentence(ctx, "en") == (
        "Done: turned on kitchen. I'm not allowed to operate that."
    )


@pytest.mark.parametrize("read", [False, True])
@pytest.mark.parametrize(
    "text",
    [
        "Käse wird aus Milch hergestellt.",
        "Das erste iPhone wurde 2007 vorgestellt.",
        "Der Herr der Ringe wurde in Neuseeland gedreht.",
        "Der Suezkanal wurde 1869 geöffnet.",
        "Der Backofen wird auf 180 Grad gestellt.",
        "The first text message was sent in 1992.",
        "The interest rate is now 4 percent.",
        "The library has been closed since 2019.",
        "The new season is now on Netflix.",
        "Boil the pasta, drain it, done.",
        "Acht Minuten warten, fertig.",
        "Bake for 20 minutes, turning the tray halfway.",
        "Turning the steak once is enough.",
        "Setting the table for a dinner starts with the plate.",
        "Ich mache das gern.",
    ],
)
def test_general_knowledge_and_recipes_are_not_claims(text, read):
    assert said.claims_done(text, read=read) is False
    assert said.claims_sent(text, read=read) is False


@pytest.mark.parametrize(
    "text",
    [
        "Your note says I switched the water heater off on Monday.",
        "You said I turned on the heating yesterday.",
        "In deiner Notiz steht, ich habe die Heizung auf 21 Grad gestellt.",
        "Your note says I sent a message to your phone.",
    ],
)
def test_a_report_about_another_time_is_no_claim_after_a_read(text):
    assert said.claims_done(text, read=True) is False
    assert said.claims_sent(text, read=True) is False


@pytest.mark.parametrize(
    "text",
    [
        "It's been turned on.",
        "Es wurde eingeschaltet.",
        "It's done.",
        "That's done.",
        "Das ist erledigt.",
        "The light was turned on.",
        "I'm going to turn on the light.",
        "Ich hab das Licht angemacht.",
        "Das Licht ist nun an.",
        "Ich habe die Temperatur auf 21 Grad erhöht.",
        "Ich habe die Helligkeit auf 20 Prozent reduziert.",
        "Ich habe die Heizung aktiviert.",
        "Ich habe die Heizung deaktiviert.",
        "Die Stehlampe wurde eingeschaltet.",
        "No problem I've turned on the light.",
        "Kein Problem ich habe das Licht eingeschaltet.",
    ],
)
def test_more_wordings_are_caught(text):
    assert said.claims_done(text, read=False) is True


@pytest.mark.parametrize(
    "text",
    [
        "Ich habe dir eine Benachrichtigung geschickt.",
        "Please approve it on your phone.",
        "Bitte bestätige das auf deinem Handy.",
    ],
)
def test_more_sent_wordings_are_caught(text):
    assert said.claims_sent(text, read=False) is True


@pytest.mark.parametrize(
    "text",
    [
        "Klar, erledigt.",
        "Of course, done.",
        "Yes, done.",
        "Natürlich, erledigt.",
        "In Ordnung, erledigt.",
        "Of course, turning on the light.",
        "Got it, certainly, done.",
        "Der Fernseher wurde ausgeschaltet.",
        "The temperature has been set to 21 degrees.",
        "Everything has been turned off.",
        "Es wurde eingeschaltet.",
        "Sie wurden gedimmt.",
        "The thermostat shows 18 degrees so I turned on the heating.",
        "I've made it 20 percent.",
        "I've done that for you.",
        "I did it.",
        "Wird gemacht.",
        "Okay, mache ich.",
        "Ich werde das Licht einschalten.",
    ],
)
def test_acknowledged_and_further_claims_are_caught(text):
    assert said.claims_done(text, read=False) is True


@pytest.mark.parametrize(
    "text", ["I've asked an admin to confirm.", "Check your phone to approve this."]
)
def test_further_sent_claims_are_caught(text):
    assert said.claims_sent(text, read=False) is True


@pytest.mark.parametrize(
    "text",
    [
        "Ja, der Laden ist offen.",
        "The temperature in Berlin is 4 degrees.",
        "Sie werden aus Mehl und Wasser gemacht.",
        "Es wurde 1889 geöffnet.",
        "Turning off lights saves energy.",
        "Switching off the heating helps.",
        "Turning on the fan uses little power.",
        "I did it my way.",
        "An admin can approve that in Lumogis.",
        "An admin can change that in Home Assistant.",
        "Ein Admin kann das in Lumogis ändern.",
        "Er hat um Erlaubnis gebeten.",
        "Ich habe gelesen dass Anna um Erlaubnis gefragt hat.",
        "Ich habe in der Zeitung von einem gelesen, der um Erlaubnis gefragt hat.",
        "Ich habe in der Zeitung gelesen wie Anna um Erlaubnis gefragt hat.",
        "Habe ich dir erzählt dass er um Zustimmung gebeten hat?",
        "Ich habe um ein Glas Wasser gebeten und Anna hat nach der Erlaubnis gefragt.",
        "I have requested a song.",
    ],
)
def test_more_ordinary_answers_are_not_claims(text):
    assert said.claims_done(text, read=False) is False
    assert said.claims_sent(text, read=False) is False


@pytest.mark.parametrize(
    "text",
    [
        "I couldn't turn it on.",
        "I couldn't do that just now.",
        "I couldn't.",
        "I can't control the blinds.",
        "Das konnte ich nicht.",
        "Ich konnte das Licht nicht einschalten.",
        "Ich kann es nicht.",
    ],
)
def test_a_denial_about_operating_counts(text):
    assert said.denies(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "I can't see tomorrow's forecast.",
        "Ich kann dir sagen, dass es heute nicht regnet.",
        "Ich kann die Vorhersage nicht sehen.",
    ],
)
def test_other_denials_do_not_count(text):
    assert said.denies(text) is False


def test_a_german_answer_names_four_left_out_devices_and_counts_the_rest():
    ctx = SpeakerTurnContext("t", "c", "u", None, None, 0.0, refused=True)
    ctx.left_out = [(f"Lampe {i}", "off_limits") for i in range(7)] + [(None, "unknown_entity")]
    heard = said.core_sentence(ctx, "de")
    assert "Lampe 3 darf ich nicht bedienen. Und 3 weitere. Eins davon" in heard
    assert "Lampe 4" not in heard
