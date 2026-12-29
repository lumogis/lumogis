# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How the Home Assistant component speaks in Lumogis's voice (LUM-1218).

``speech.py`` and ``api.py`` are loaded by path, without Home Assistant; the client talks to a
real local HTTP server, so it fails the way it would at home. ``tts.py`` is loaded against stub
Home Assistant modules. The live path is ``integration/test_ha_speaker_voice_live.py``.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import logging
import random
import struct
import sys
import types
import wave
from pathlib import Path

import pytest
from aiohttp import ClientSession
from aiohttp import web
from aiohttp.test_utils import TestServer

COMP = Path(__file__).resolve().parents[2] / "clients/home-assistant/custom_components/lumogis"
PKG = "lumogis_component_voice"

_package = types.ModuleType(PKG)
_package.__path__ = [str(COMP)]
sys.modules[PKG] = _package
speech = importlib.import_module(f"{PKG}.speech")
api = importlib.import_module(f"{PKG}.api")

SECRET = "Anna's hospital letter arrived."


def _wav(samples: bytes = b"\x01\x02" * 8, rate: int = 24000, channels=1, width=2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(samples)
    return buf.getvalue()


# ── pieces ──────────────────────────────────────────────────────────────────

ANSWERS = [
    "The kitchen light is off.",
    "Yes. The front door is locked, and the garage has been closed since ten this morning.",
    "Sure. You need flour, water, yeast and a little salt, then a warm place and some patience.",
    "Dr. Smith said the results are fine and there is nothing to worry about until spring.",
    "The meeting starts at 7.30 in the morning and runs until about quarter past nine today.",
    "Here is the list:\n1. Peas\n2. Bread\n3. Milk\n4. Two dozen eggs from the farm down the road.",
    "It costs $12.50 for the small one, $18.75 for the large one, and $3 for delivery.",
    "Die Haustür ist abgeschlossen, das Garagentor ist seit zehn Uhr zu und alle Fenster auch.",
    "Well, that depends on the weather, but I would water the tomatoes this evening anyway.",
    "Your freezer list has peas, two loaves of bread, a tub of stock and the rest of the soup.",
    "OK. The heating is now at 20 degrees in the living room and 18 degrees in both bedrooms.",
    "No. Nothing was recorded at the front door between six in the evening and six today.",
    "There are three windows open: the kitchen pane, the left sash and the bathroom skylight.",
    "I can't tell who's asking, so please ask me that in Lumogis. Everything else I can do.",
    "Bread is made by mixing flour, water, yeast and a little salt. Then the dough rests, "
    "rises and doubles for about an hour in a warm place. After that you knock it back.",
    "The boiler warranty from the installer runs out at the end of next March.",
    "Those are now entirely your responsibilities and nobody else is going to do them for you.",
    "Mr. J. Smith, e.g. the man next door, rang about the fence, the hedge etc. on Monday.",
    "To reset it, hold the button for ten seconds; the light blinks twice; then let go of it.",
    "Good morning! It is 14 degrees, cloudy, with rain expected from about three o'clock on.",
    "The washing machine finished at 14:05 and the dryer still has about twenty minutes left.",
    "Absolutely. The quick brown fox jumps over the lazy dog and keeps running all day long.",
    "I added milk, eggs and bread to the shopping list, and coffee was already on it anyway.",
    "Mum is home. Dad is away. The cat flap was last used at four o'clock this afternoon.",
    "Sorry, I couldn't see the house just now, so I don't know whether the garage is open.",
    "A good rule of thumb is one litre of water for every hundred grams of dried pasta you cook.",
    "Turn left at the end of the road, carry on past the school and it is the third house there.",
    "Sunrise is at 7.12 and sunset at 16.48, which gives you a little over nine hours of light.",
    "The front door is locked. The lights in the kitchen are still on.",
    "🍞 Bread day! Flour, water, yeast and salt are all on the shelf 🧂, so you are ready to go.",
]
LONG_WORD = "a" * 900


def _generated() -> list[str]:
    words = (
        "a the of and it you bread flour water oven warm place about hour freezer list peas "
        "warranty boiler installer March before after then because until really carefully"
    ).split()
    out = []
    for seed in range(500):
        rnd = random.Random(seed)
        sentences = [rnd.choice(["Sure.", "Yes.", "OK.", "Well,", "No.", "Right then."])]
        for _ in range(rnd.randint(1, 8)):
            n = rnd.randint(1, 3) if rnd.random() < 0.2 else rnd.randint(5, 26)
            chosen = [rnd.choice(words) for _ in range(n)]
            for i in range(2, n - 2):
                if rnd.random() < 0.12:
                    chosen[i] += ","
            sentences.append(" ".join(chosen).capitalize() + rnd.choice("..?!"))
        out.append(" ".join(sentences))
    for seed in range(1500):  # two or three plain sentences, the usual answer about the house
        rnd = random.Random(seed)
        sentences = [
            " ".join(rnd.choices(words, k=rnd.randint(2, 10))).capitalize() + "."
            for _ in range(rnd.randint(2, 3))
        ]
        out.append(" ".join(sentences))
    return out


ALL_ANSWERS = [*ANSWERS, LONG_WORD, *_generated()]


def test_pieces_lose_and_double_nothing_and_keep_their_lengths():
    for text in ALL_ANSWERS:
        flat = " ".join(text.split())
        cut = speech.pieces(text)
        at = 0
        for piece in cut:
            assert flat.startswith(piece, at), (flat, cut)
            at += len(piece)
            at += flat[at : at + 1] == " "
        assert at == len(flat), (flat, cut)
        assert max(map(len, cut)) <= 125, cut
        if len(cut) > 1:
            assert min(map(len, cut[:-1])) >= 15 and len(cut[-1]) >= 10, cut


def test_a_short_text_is_one_piece_and_no_text_is_none():
    assert speech.pieces("Yes. It is off.") == ["Yes. It is off."]
    assert speech.pieces(" \n ") == []


def test_a_long_word_is_cut_hard():
    cut = speech.pieces(LONG_WORD)
    assert "".join(cut) == LONG_WORD and all(len(p) <= 135 for p in cut) and len(cut) > 5


@pytest.mark.parametrize(
    "text",
    [
        "We asked the man who fixes it, Dr. Jones of course. He said it will take another week.",
        "We asked the man who fixes it, J. Jones of course. He said it will take another week.",
        "1. Peas and carrots from the garden. Then the bread and everything else on the list.",
    ],
)
def test_no_sentence_ends_after_a_title_an_initial_or_a_list_number(text):
    first = speech.pieces(text)[0]
    assert not first.endswith(("Dr.", "J.", "1."))


def test_the_pieces_leave_no_gap():
    """Measured times, 1.6 times slower to make than on an idle computer, one at a time."""
    for text in ALL_ANSWERS:
        if text == LONG_WORD:
            continue
        ready = played = 0.0
        for number, piece in enumerate(speech.pieces(text)):
            ready += 1.6 * (0.35 + 0.02 * len(piece))
            if number:
                assert ready - played <= 0.1, (text, speech.pieces(text), number)
            played = max(ready, played) + 0.2 + 0.055 * len(piece)


# ── the sound ───────────────────────────────────────────────────────────────


def test_wav_samples_of_a_good_file():
    assert speech.wav_samples(_wav(b"\x01\x02\x03\x04", rate=22050)) == (22050, b"\x01\x02\x03\x04")


@pytest.mark.parametrize(
    "audio",
    [
        _wav(b"\x00" * 8, channels=2),
        _wav(b"\x00" * 8, width=1),
        _wav(b""),
        _wav()[:-3],
        _wav()[:20],
        b"not a wav file at all",
    ],
)
def test_wav_samples_refuses_anything_else(audio):
    with pytest.raises(ValueError):
        speech.wav_samples(audio)


async def _chunks(*parts: bytes):
    for part in parts:
        yield part


async def _all(gen) -> list[bytes]:
    return [chunk async for chunk in gen]


async def test_samples_after_header_over_split_chunks_and_extra_parts():
    header = speech.stream_header(24000)
    extra = b"LIST" + struct.pack("<I", 3) + b"abc\x00"
    whole = header[:36] + extra + header[36:] + b"SAMPLES!"
    for size in (1, 5, 13, len(whole)):
        parts = [whole[i : i + size] for i in range(0, len(whole), size)]
        out = await _all(speech.samples_after_header(_chunks(*parts)))
        assert b"".join(out) == b"SAMPLES!" and all(out)


@pytest.mark.parametrize(
    "stream",
    [
        b"RIFF\xff\xff\xff\xffWAVE" + (b"junk" + struct.pack("<I", 1000) + b"x" * 1000) * 6,
        b"ID3 this is an mp3 file",
        speech.stream_header(24000)[:30],
    ],
)
async def test_samples_after_header_gives_up(stream):
    with pytest.raises(ValueError):
        await _all(speech.samples_after_header(_chunks(stream)))


# ── when Lumogis speaks and when the other voice does ────────────────────────

PIPER = speech.Fallback("tts.piper", "en_US", "en_US-amy")
# Three pieces.
ANSWER = "Here is the first part of it. And here is part two. Then comes part three."
PIECES = speech.pieces(ANSWER)
HEADER = speech.stream_header(24000)


class Home:
    """The Home Assistant parts ``Speech`` is given, and a clock."""

    def __init__(self, make=None, fallback=PIPER):
        self.make_calls: list[tuple] = []
        self.played: list[tuple] = []
        self.not_clean = 0
        self.now = 1000.0
        self.fallback = fallback
        self.fail_from: dict[int, BaseException] = {}
        self.fallback_error: BaseException | None = None
        self._make = make
        self.speech = speech.Speech(
            make=self.make,
            find_fallback=lambda language: self.fallback,
            play_fallback=self.play,
            on_not_clean=self._count,
            clock=lambda: self.now,
        )

    def _count(self):
        self.not_clean += 1

    async def make(self, text, language, timeout_s):
        self.make_calls.append((text, language, timeout_s))
        if self._make:
            return await self._make(text, language, timeout_s)
        if error := self.fail_from.get(len(self.make_calls)):
            raise error
        return _wav()

    async def play(self, fallback, text, rate):
        self.played.append((fallback, text, rate))
        if self.fallback_error:
            raise self.fallback_error
        yield speech.stream_header(rate) + b"PI"
        yield b"PER"

    def waits(self) -> list[float]:
        return [round(call[2], 2) for call in self.make_calls]

    async def say(self, text=ANSWER, language="en") -> list[bytes]:
        return await _all(self.speech.audio(text, language))


def test_the_answer_used_here_has_three_pieces():
    assert len(PIECES) == 3


async def test_all_of_it_in_lumogis_voice_under_one_header():
    home = Home()
    out = await home.say()
    assert out == [HEADER, *[b"\x01\x02" * 8] * 3]
    assert [call[:2] for call in home.make_calls] == [(piece, "en") for piece in PIECES]
    assert home.played == [] and home.not_clean == 0


def _seconds(count: float) -> bytes:
    return _wav(bytes(2 * int(24000 * count)))


async def test_a_later_piece_is_waited_for_only_while_sound_is_left():
    home = Home()

    async def make(text, language, timeout_s):
        if len(home.make_calls) == 2:
            home.now += 3  # slow, and 5 of 8 seconds are left
        return _seconds(8)

    home._make = make
    await home.say()
    # A second before the sound ends the other voice has to begin.
    assert home.waits() == [10.0, 7.0, 12.0]

    home = Home()

    async def late(text, language, timeout_s):
        if len(home.make_calls) == 2:
            home.now += 60  # played out long ago: a new start, not a debt
        return _seconds(8)

    home._make = late
    await home.say()
    assert home.waits() == [10.0, 7.0, 7.0]

    home = Home(fallback=None)
    home._make = make
    await home.say()
    assert home.waits() == [10.0, 15.0, 15.0]


def test_the_wait_for_a_later_piece():
    piece = "x" * 50  # planned with 2.45 s
    assert speech.later_timeout(piece, 60) == 15.0
    assert speech.later_timeout(piece, 6) == 5.0
    assert speech.later_timeout(piece, 3) == pytest.approx(2.45)
    assert speech.later_timeout(piece, 1.5) == pytest.approx(1.75)
    assert speech.later_timeout(piece, -5) == 0.5  # never 0, which is no limit at all


def test_every_piece_gets_the_time_it_was_planned_with():
    for text in ALL_ANSWERS:
        if text == LONG_WORD:
            continue
        ready = 0.0
        played = 0.0
        for number, piece in enumerate(speech.pieces(text)):
            making = 1.6 * (0.35 + 0.02 * len(piece))
            if number:
                assert making <= speech.later_timeout(piece, played - ready), (text, number)
            ready += making
            played = max(ready, played) + 0.2 + 0.055 * len(piece)


async def test_the_message_is_joined_and_an_empty_one_raises():
    home = Home()
    await home.say("  Yes,\n  it   is. ")
    assert home.make_calls[0][0] == "Yes, it is."
    with pytest.raises(speech.SpeakFailed):
        await home.say(" \n ")


def _answer(status, code=None, *, content_type="application/json", body=None, headers=None):
    async def handler(_request):
        raw = body if body is not None else b'{"error": "%s"}' % str(code).encode()
        return web.Response(
            status=status, body=raw, content_type=content_type, headers=headers or {}
        )

    return handler


async def _slow(_request):
    await asyncio.sleep(1)
    return web.Response(body=_wav(), content_type="audio/wav")


@pytest.fixture
async def lumogis():
    """A local server standing in for Core, and the real client pointed at it."""
    state = types.SimpleNamespace(handler=_answer(200), requests=[])

    async def route(request):
        state.requests.append(
            (request.path, request.headers.get("Authorization"), await request.json())
        )
        return await state.handler(request)

    app = web.Application()
    app.router.add_post("/{tail:.*}", route)
    server = TestServer(app)
    await server.start_server()
    async with ClientSession() as session:
        client = api.LumogisClient(session, str(server.make_url("")), "lspk_test")
        state.client = client
        state.make = lambda text, language, timeout_s: client.speak(text, language, 0.3)
        yield state
    await server.close()


async def test_the_client_sends_the_piece_and_the_token(lumogis):
    lumogis.handler = _answer(200, content_type="audio/wav", body=_wav())
    assert await lumogis.client.speak("Hi.", "de-AT", 5) == _wav()
    await lumogis.client.speak("Hi.", None, 5)
    assert lumogis.requests == [
        ("/api/v1/house/speak", "Bearer lspk_test", {"text": "Hi.", "language": "de-AT"}),
        ("/api/v1/house/speak", "Bearer lspk_test", {"text": "Hi."}),
    ]


async def test_the_wait_is_not_rounded_up():
    # The other voice has a second to begin; aiohttp may use it up for a wait of 5 s or more.
    asked = []

    def post(url, **kwargs):
        asked.append(kwargs["timeout"])
        raise TimeoutError

    client = api.LumogisClient(types.SimpleNamespace(post=post), "http://core", "lspk_test")
    with pytest.raises(api.SpeakFailed):
        await client.speak("Hi.", "en", 15.0)
    assert asked[0].total == 15.0 and asked[0].ceil_threshold > 15.0


SPEAKS_ANOTHER = _answer(422, "voice_language")


@pytest.mark.parametrize(
    ("handler", "pauses"),
    [
        (SPEAKS_ANOTHER, False),
        (_answer(503, "tts_busy"), False),
        (_answer(413, "too_large"), False),
        (_answer(422, "tts_text_too_long"), False),
        (_answer(429, "rate_limited"), False),
        (_answer(401, "speaker_token_required"), True),
        (_answer(404, "not_found"), True),
        (_answer(503, "tts_model_missing"), True),
        (_answer(503, "unavailable"), True),
        (_answer(302, headers={"Location": "/elsewhere"}), True),
        (_answer(400, "x"), True),
        (_answer(403, "x"), True),
        (_answer(500, body=b"<html>oh</html>", content_type="text/html"), True),
        (_answer(200, body=_wav(), content_type="audio/mpeg"), True),
        (_answer(200, body=b"0" * (2 * 1024 * 1024 + 1), content_type="audio/wav"), True),
        (_answer(200, body=b"RIFF garbage", content_type="audio/wav"), True),
        (_slow, False),
    ],
    ids=[
        "language",
        "busy",
        "too-large",
        "other-422",
        "rate",
        "token",
        "old-core",
        "no-voice",
        "unavailable",
        "redirect",
        "400",
        "403",
        "500",
        "content-type",
        "over-2MB",
        "bad-wav",
        "timeout",
    ],
)
async def test_each_failure_hands_the_whole_answer_over(lumogis, handler, pauses):
    lumogis.handler = handler
    home = Home(make=lumogis.make)
    out = await home.say()
    assert out == [HEADER, b"PI", b"PER"]
    assert home.played == [(PIPER, " ".join(PIECES), 24000)]
    # For a language Lumogis doesn't speak, the other voice is the right one.
    assert home.not_clean == (0 if handler is SPEAKS_ANOTHER else 1)
    assert len(lumogis.requests) == 1

    await home.say()
    assert len(lumogis.requests) == (1 if pauses else 2)  # a pause skips Lumogis
    home.now += 61
    await home.say()
    assert len(lumogis.requests) == (2 if pauses else 3)


async def test_with_no_connection_the_fallback_speaks_and_a_pause_follows():
    async with ClientSession() as session:
        client = api.LumogisClient(session, "http://127.0.0.1:1", "lspk_test")
        home = Home(make=client.speak)
        assert await home.say() == [HEADER, b"PI", b"PER"]
        await home.say()
    assert len(home.make_calls) == 1 and len(home.played) == 2


async def test_a_second_timeout_in_a_row_pauses_and_a_good_piece_resets():
    home = Home()
    slow = api.SpeakFailed(speech.TIMEOUT)
    home.fail_from = {1: slow, 5: slow, 6: slow}
    await home.say()  # 1: timeout, no pause
    await home.say()  # 2, 3, 4: all good, the count starts over
    await home.say()  # 5: timeout
    await home.say()  # 6: the second in a row
    assert len(home.make_calls) == 6
    await home.say()
    assert len(home.make_calls) == 6  # paused


async def test_a_busy_voice_in_the_middle_pauses_nothing():
    home = Home()
    home.fail_from = {2: api.SpeakFailed("its voice is busy")}
    assert await home.say() == [HEADER, b"\x01\x02" * 8, b"PI", b"PER"]
    assert home.played == [(PIPER, " ".join(PIECES[1:]), 24000)]
    assert home.not_clean == 1
    await home.say()
    assert len(home.make_calls) == 5


async def test_the_rest_keeps_the_rate_begun():
    home = Home()

    async def make(text, language, timeout_s):
        if len(home.make_calls) == 1:
            return _wav(rate=16000)
        return _wav(rate=24000)  # another rate later counts as a failure

    home._make = make
    out = await home.say()
    assert out[0] == speech.stream_header(16000) and out[-2:] == [b"PI", b"PER"]
    assert home.played == [(PIPER, " ".join(PIECES[1:]), 16000)]
    assert home.not_clean == 1
    await home.say()
    assert len(home.make_calls) == 2  # paused


async def test_without_a_fallback_lumogis_is_tried_in_a_pause():
    home = Home(fallback=None)
    home.fail_from = {1: api.SpeakFailed("not reachable", pause=True)}
    with pytest.raises(speech.SpeakFailed):
        await home.say()
    assert home.not_clean == 1
    assert (await home.say())[0] == HEADER
    assert home.not_clean == 1  # spoken as it should be, so it may be found again


async def test_without_a_fallback_lumogis_reads_a_language_it_does_not_speak():
    home = Home(fallback=None)
    home.fail_from = {1: api.SpeakFailed(speech.LANGUAGE)}
    assert await home.say(language="de") == [HEADER, *[b"\x01\x02" * 8] * 3]
    assert [call[:2] for call in home.make_calls] == [
        (PIECES[0], "de"),
        *[(piece, None) for piece in PIECES],
    ]
    assert home.not_clean == 1  # in the wrong language: not to be found again
    home.fail_from = {5: api.SpeakFailed(speech.LANGUAGE), 6: api.SpeakFailed(speech.LANGUAGE)}
    with pytest.raises(api.SpeakFailed):  # and never asks for ever
        await home.say(language="de")
    assert len(home.make_calls) == 6


async def test_without_a_fallback_a_break_in_the_middle_ends_the_sound():
    home = Home(fallback=None)
    home.fail_from = {2: api.SpeakFailed("not reachable", pause=True)}
    assert await home.say() == [HEADER, b"\x01\x02" * 8]
    assert home.not_clean == 1


async def test_a_fallback_that_fails_raises_only_when_nothing_was_heard():
    home = Home()
    # Home Assistant's own error for a voice without sound names the whole message.
    home.fallback_error = RuntimeError(f'No audio from piper for "{ANSWER}"')
    home.fail_from = {1: api.SpeakFailed("not reachable"), 3: api.SpeakFailed("not reachable")}
    with pytest.raises(api.SpeakFailed) as caught:
        await home.say()
    assert str(caught.value) == "no voice could speak it"
    assert caught.value.__cause__ is None
    assert await home.say() == [HEADER, b"\x01\x02" * 8]
    assert home.not_clean == 2


async def test_a_fallback_that_ends_after_its_header_has_not_spoken():
    async def header_only(fallback, text, rate):
        yield speech.stream_header(rate)

    home = Home()
    home.speech._play_fallback = header_only  # a streaming voice whose server went away
    home.fail_from = {1: api.SpeakFailed("not reachable")}
    with pytest.raises(api.SpeakFailed):
        await home.say()
    assert home.not_clean == 1


async def test_a_language_for_the_other_voice_may_be_kept_once_spoken_to_its_end():
    home = Home()
    refused = api.SpeakFailed(speech.LANGUAGE)
    home.fail_from = {1: refused, 2: refused}
    await home.say(language="de")
    assert len(home.played) == 1 and home.not_clean == 0
    home.fallback_error = RuntimeError("piper is off")
    with pytest.raises(api.SpeakFailed):
        await home.say(language="de")
    assert home.not_clean == 1


async def test_only_signs_are_a_moment_of_silence_and_ask_nobody():
    home = Home()
    (sound,) = await home.say("\U0001f44d !")
    assert sound.startswith(HEADER) and not any(sound[44:]) and len(sound) == 44 + 4800
    assert home.make_calls == [] and home.not_clean == 0


async def test_a_word_cut_hard_reaches_the_other_voice_whole():
    home = Home()
    home.fail_from = {2: api.SpeakFailed("its voice is busy")}
    await home.say("x" * 400)
    assert home.played[0][1] == "x" * 280


async def test_a_cancelled_call_is_no_failure():
    home = Home()
    home.fail_from = {1: asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await home.say()
    assert home.played == []
    await home.say()
    assert len(home.make_calls) == 4  # no pause


async def test_the_log_says_it_once_and_never_the_text(caplog):
    caplog.set_level(logging.DEBUG)
    home = Home()
    refused = api.SpeakFailed("its voice is busy")
    home.fail_from = {1: refused, 2: refused}
    await home.say(SECRET)
    await home.say(SECRET)
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "its voice is busy" in warnings[0].getMessage()
    assert "tts.piper" in warnings[0].getMessage()
    await home.say(SECRET)  # spoken by Lumogis
    home.fail_from[4] = refused
    await home.say(SECRET)
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 2
    home.fallback_error = RuntimeError(SECRET)
    home.fail_from[6] = refused
    await home.say(ANSWER)
    assert "hospital" not in caplog.text


async def test_a_language_it_does_not_speak_is_not_a_warning(caplog):
    caplog.set_level(logging.DEBUG)
    home = Home()
    home.fail_from = {1: api.SpeakFailed(speech.LANGUAGE)}
    await home.say(language="de")
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# ── tts.py against stub Home Assistant modules ───────────────────────────────


class _Voice:
    def __init__(self, voice_id):
        self.voice_id = voice_id


class _Engine:
    def __init__(self, *languages, voices=("amy", "bob")):
        self.supported_languages = list(languages)
        self._voices = voices

    def async_get_supported_voices(self, language):
        return [_Voice(v) for v in self._voices] or None


class _House:
    """Home Assistant as ``tts.py`` sees it: engines and assistants."""

    def __init__(self):
        self.engines: list[_Engine] = []
        self.pipelines: list = []
        self.preferred = None
        self.streams: list = []
        self.data = {"tts_component": types.SimpleNamespace(entities=self.engines)}
        self.config = types.SimpleNamespace(components={"assist_pipeline"}, language="en")

    def add(self, entity_id, engine, platform="wyoming"):
        engine.entity_id = entity_id
        engine.platform = types.SimpleNamespace(platform_name=platform)
        self.engines.append(engine)

    def pipeline(self, engine, language, voice=None):
        made = types.SimpleNamespace(
            id=f"p{len(self.pipelines)}",
            tts_engine=engine,
            tts_language=language,
            tts_voice=voice,
        )
        self.pipelines.append(made)
        return made


@pytest.fixture
def ha(monkeypatch):
    house = _House()

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
        return mod

    class Stream:
        def __init__(self, engine, language, options):
            self.call = [engine, language, options]
            self.use_file_cache = True

        def async_set_message(self, message):
            assert not self.use_file_cache, "the other voice's sound would be stored as well"
            self.call.append(message)
            house.streams.append(tuple(self.call))

        async def async_stream_result(self):
            yield speech.stream_header(24000) + b"other voice"

    class Entity:
        hass = house
        entity_id = "tts.lumogis"

    class Error(Exception):
        pass

    tts_stub = module(
        "homeassistant.components.tts",
        DATA_COMPONENT="tts_component",
        ATTR_PREFERRED_FORMAT="preferred_format",
        ATTR_PREFERRED_SAMPLE_RATE="preferred_sample_rate",
        ATTR_PREFERRED_SAMPLE_CHANNELS="preferred_sample_channels",
        ATTR_PREFERRED_SAMPLE_BYTES="preferred_sample_bytes",
        ATTR_VOICE="voice",
        TextToSpeechEntity=Entity,
        TTSAudioRequest=types.SimpleNamespace,
        TTSAudioResponse=lambda extension, data_gen: types.SimpleNamespace(
            extension=extension, data_gen=data_gen
        ),
        async_create_stream=lambda hass, engine, language, options: Stream(
            engine, language, options
        ),
    )
    assist = module(
        "homeassistant.components.assist_pipeline",
        async_get_pipeline=lambda hass: (
            next(p for p in house.pipelines if p.id == house.preferred)
            if house.preferred
            else types.SimpleNamespace(id=None)
        ),
        async_get_pipelines=lambda hass: list(house.pipelines),
    )
    module("homeassistant")
    module("homeassistant.components", tts=tts_stub, assist_pipeline=assist)
    module("homeassistant.config_entries", ConfigEntry=object)
    module("homeassistant.core", HomeAssistant=object)
    module("homeassistant.exceptions", HomeAssistantError=Error)
    module("homeassistant.helpers")
    module("homeassistant.helpers.entity_platform", AddConfigEntryEntitiesCallback=object)
    monkeypatch.delitem(sys.modules, f"{PKG}.tts", raising=False)
    house.tts = importlib.import_module(f"{PKG}.tts")
    house.error = Error
    house.assist = assist
    return house


def test_the_fallback_is_an_assistants_choice_the_preferred_first(ha):
    ha.add("tts.piper", _Engine("en_US", voices=("joe",)))
    ha.add("tts.other", _Engine("en_GB", voices=("alan",)))
    ha.pipeline("tts.other", "en_GB", "alan")
    ha.preferred = ha.pipeline("tts.piper", "en_US", "joe").id
    assert ha.tts.find_fallback(ha, "en") == ("tts.piper", "en_US", "joe")
    ha.preferred = None
    assert ha.tts.find_fallback(ha, "en") == ("tts.other", "en_GB", "alan")


def test_an_engine_an_assistant_uses_also_speaks_its_other_languages(ha):
    ha.add("tts.piper", _Engine("de_DE", "en_GB"))
    ha.pipeline("tts.piper", "en_GB", "bob")
    assert ha.tts.find_fallback(ha, "en-US") == ("tts.piper", "en_GB", "bob")
    assert ha.tts.find_fallback(ha, "de-AT") == ("tts.piper", "de_DE", "amy")  # passed exactly
    assert ha.tts.find_fallback(ha, "DE_ch") == ("tts.piper", "de_DE", "amy")
    assert ha.tts.find_fallback(ha, "fr") is None


def test_a_wyoming_voice_no_assistant_uses_is_never_chosen(ha):
    # It can itself be a bridge to an online service.
    ha.add("tts.bridge", _Engine("de_DE", "en_US", "fr_FR"))
    assert ha.tts.find_fallback(ha, "en") is None
    ha.add("tts.piper", _Engine("en_US"))
    ha.pipeline("tts.piper", "en_US", "amy")
    ha.pipeline("tts.lumogis", "en")
    assert ha.tts.find_fallback(ha, "en") == ("tts.piper", "en_US", "amy")
    assert ha.tts.find_fallback(ha, "de") is None
    assert "de" not in _entity(ha, None).supported_languages


def test_an_online_voice_is_never_chosen(ha):
    ha.add("tts.home_assistant_cloud", _Engine("en_US"), platform="cloud")
    ha.add("tts.lumogis", _Engine("en"), platform="lumogis")
    for engine in ("tts.home_assistant_cloud", "tts.lumogis", "cloud"):
        ha.pipeline(engine, "en_US")
    assert ha.tts.find_fallback(ha, "en") is None


def test_a_choice_that_cannot_be_used_is_passed_over(ha):
    ha.add("tts.piper", _Engine("en_US", voices=()))
    ha.pipeline("tts.gone", "en_US")
    ha.pipeline("tts.piper", "en_AU", "removed")  # no longer offered by that engine
    assert ha.tts.find_fallback(ha, "en") == ("tts.piper", "en_US", None)
    ha.add("tts.second", _Engine("en_GB"))
    ha.pipeline("tts.second", "en_GB", "deleted")
    ha.pipeline("tts.second", "en_GB", "bob")
    assert ha.tts.find_fallback(ha, "en") == ("tts.second", "en_GB", "bob")


def test_without_assistant_data_there_is_no_other_voice(ha, monkeypatch):
    ha.config.components = set()
    monkeypatch.setattr(ha.assist, "async_get_pipelines", lambda hass: pytest.fail("not loaded"))
    ha.add("tts.piper", _Engine("en_US"))
    assert ha.tts.find_fallback(ha, "en") is None
    assert "en" in _entity(ha, None).supported_languages


async def test_the_other_voice_is_asked_through_home_assistant_for_the_same_sound(ha):
    out = await _all(
        ha.tts.play_fallback(ha, speech.Fallback("tts.piper", "en_US", "amy"), "Hi", 7)
    )
    assert out == [speech.stream_header(24000) + b"other voice"]
    await _all(ha.tts.play_fallback(ha, speech.Fallback("tts.piper", "en_US", None), "Ho", 24000))
    wanted = {
        "preferred_format": "wav",
        "preferred_sample_channels": 1,
        "preferred_sample_bytes": 2,
    }
    assert ha.streams == [
        ("tts.piper", "en_US", {**wanted, "preferred_sample_rate": 7, "voice": "amy"}, "Hi"),
        ("tts.piper", "en_US", {**wanted, "preferred_sample_rate": 24000}, "Ho"),
    ]


def _entity(ha, make):
    entry = types.SimpleNamespace(entry_id="abc", runtime_data=types.SimpleNamespace(speak=make))
    return ha.tts.LumogisTextToSpeechEntity(entry)


async def _ask(entity, language="en"):
    request = types.SimpleNamespace(
        language=language, options={}, message_gen=_chunks("Hello ", "there.")
    )
    response = await entity.async_stream_tts_audio(request)
    assert response.extension == "wav"
    return await _all(response.data_gen)


async def test_stored_sound_is_given_up_after_a_message_that_was_not_clean(ha):
    ha.add("tts.piper", _Engine("en_US"))
    ha.pipeline("tts.piper", "en_US")
    failing = False
    said = []

    async def make(text, language, timeout_s):
        said.append(text)
        if failing:
            raise api.SpeakFailed("its voice is busy")
        return _wav()

    entity = _entity(ha, make)
    take = entity._attr_default_options
    assert list(take) == entity._attr_supported_options
    await _ask(entity)
    assert entity._attr_default_options == take and said == ["Hello there."]
    failing = True
    await _ask(entity)
    assert entity._attr_default_options != take
    assert _entity(ha, make)._attr_default_options != take  # new at every start


async def test_nothing_at_all_to_speak_with_is_an_error_without_the_text(ha):
    async def make(text, language, timeout_s):
        raise api.SpeakFailed("not reachable")

    with pytest.raises(ha.error) as caught:
        await _ask(_entity(ha, make))
    assert "Hello" not in str(caught.value)


def test_a_language_an_assistant_uses_stays_while_wyoming_is_away(ha):
    ha.pipeline("tts.piper", "de_DE")
    ha.pipeline("tts.lumogis", "de")
    ha.pipeline("tts.other", "nl")
    assert _entity(ha, None).supported_languages == ["de", "en", "es", "fr", "it", "pt"]


def test_the_languages_grow_when_wyoming_appears(ha):
    entity = _entity(ha, None)
    assert entity.supported_languages == ["en", "es", "fr", "it", "pt"]
    ha.config.language = "de"
    assert entity.default_language == "en"
    ha.pipeline("tts.piper", "de_DE")
    ha.pipeline("tts.cloud", "ja_JP")
    ha.add("tts.piper", _Engine("de_DE", "nl_NL"))
    ha.add("tts.cloud", _Engine("ja_JP"), platform="cloud")
    assert entity.supported_languages == ["de", "en", "es", "fr", "it", "nl", "pt"]
    assert entity.default_language == "de"
