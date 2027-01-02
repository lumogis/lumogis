# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Speaking an answer in Lumogis's voice, with another voice at home as the fallback.

The answer is cut into pieces, Lumogis makes them one after the other, and each is passed on
at once under one sound header. So a failure is known to the piece, and only what is still
unsaid goes to the fallback.

This module imports nothing from Home Assistant: the Home Assistant parts are handed to
``Speech`` as functions, and Lumogis's own tests run it without Home Assistant.
"""

from __future__ import annotations

import io
import logging
import math
import re
import struct
import time
import wave
from collections.abc import AsyncGenerator
from collections.abc import AsyncIterable
from collections.abc import Awaitable
from collections.abc import Callable
from typing import NamedTuple

_LOGGER = logging.getLogger(__name__)

# A text this short is made quickly enough to wait for as a whole.
_ONE_PIECE_CHARS = 60
# A piece shorter than this sounds chopped.
_MIN_CHARS = 15
# The last piece may be this short where taking it along would leave a gap.
_MIN_REST_CHARS = 10
_FIRST_MIN_CHARS = 25
_FIRST_MAX_CHARS = 60
_FIRST_SPACE_CHARS = 45
# Keeps one piece quick to make, also while the chat model is writing.
_MAX_CHARS = 120
# Measured with the voice on a home computer's processor, in seconds: the sound of a piece, and
# the time to make it with 1.8 times in reserve.
_SOUND_S = 0.2
_SOUND_S_PER_CHAR = 0.055
_MAKE_S = 0.65
_MAKE_S_PER_CHAR = 0.036

# A dot after one of these ends no sentence (the list Talk uses).
_ABBREVIATIONS = ("dr", "mr", "mrs", "ms", "st", "no", "vs", "etc", "e.g", "i.e")

_FIRST_TIMEOUT_S = 10.0
_LATER_TIMEOUT_S = 15.0
# The other voice needs about this long to begin.
_HANDOVER_S = 1.0
# Playing begins a little after the sound is passed on.
_LATE_S = 0.25
_MIN_TIMEOUT_S = 0.5
_PAUSE_S = 60.0
# The rate of a fallback that speaks a whole answer; Lumogis's own voice has the same.
_RATE = 24000
_MAX_HEADER_BYTES = 4096

TIMEOUT = "no answer in time"
LANGUAGE = "it doesn't speak this language"
BAD_ANSWER = "bad answer"


class SpeakFailed(Exception):
    """Lumogis did not speak. ``reason`` is one of a few fixed phrases, never any text."""

    def __init__(self, reason: str, pause: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.pause = pause


class Fallback(NamedTuple):
    """Another voice of the household: engine, its own language code, and voice if one is set."""

    engine: str
    language: str
    voice: str | None


def _ends_sentence(word: str, starts_line: bool) -> bool:
    if not word.endswith((".", "!", "?", "…")):
        return False
    if not word.endswith("."):
        return True
    before = word[:-1]
    if starts_line and before.isdigit():  # "1. Peas"
        return False
    letters = re.search(r"[A-Za-z][A-Za-z.]*$", before)
    last = letters.group() if letters else ""
    initial = len(last) == 1 and last.isupper()
    return not initial and last.lower() not in _ABBREVIATIONS


def pieces(text: str) -> list[str]:
    """Cut a whole answer so that each piece is made before the sound before it has played."""
    words: list[str] = []
    sentences: set[int] = set()  # where a sentence or a part of one ends, as an index into ``s``
    marks: set[int] = set()
    at = -1
    for line in text.splitlines():
        for position, word in enumerate(line.split()):
            words.append(word)
            at += len(word) + 1
            if _ends_sentence(word, position == 0):
                sentences.add(at)
                marks.add(at)
            elif word.endswith((",", ";", ":")):
                marks.add(at)
    s = " ".join(words)
    if len(s) <= _ONE_PIECE_CHARS:
        return [s] if s else []

    def longer(start: int) -> int:
        """No good cut within the limit: the next space, or the middle of a very long word."""
        space = s.find(" ", start + _MIN_CHARS)
        end = len(s) if space < 0 else space
        return end if end - start <= _MAX_CHARS else start + _MAX_CHARS

    def first_end() -> int:
        for end in sorted(marks):
            if _FIRST_MIN_CHARS <= end <= _FIRST_MAX_CHARS:
                return end
        space = s.rfind(" ", _MIN_CHARS, _FIRST_SPACE_CHARS + 1)
        return space if space >= 0 else longer(0)

    def later_end(start: int, limit: int) -> int:
        if len(s) - start <= limit:
            return len(s)
        low, high = start + _MIN_CHARS, start + limit
        for ends in (sentences, marks):
            if found := [end for end in ends if low <= end <= high]:
                return max(found)
        space = s.rfind(" ", low, high + 1)
        return space if space >= 0 else longer(start)

    out: list[str] = []
    start = limit = 0
    sound = made = 0.0
    while start < len(s):
        if not out:
            end = first_end()
        else:
            in_time = math.floor((sound - made - _MAKE_S) / _MAKE_S_PER_CHAR)
            limit = min(_MAX_CHARS, max(_FIRST_MIN_CHARS, in_time))
            end = later_end(start, limit)
        if len(s[end:].strip()) < _MIN_CHARS:  # too little left to be spoken alone
            shorter = min(limit, len(s) - _MIN_REST_CHARS - 1 - start)
            if out and len(s) - start > limit and shorter >= _MIN_CHARS:
                end = later_end(start, shorter)  # all of it would leave a gap
            if len(s[end:].strip()) < _MIN_REST_CHARS or not out:
                end = len(s)
        piece = s[start:end].strip()
        if out:
            made += _MAKE_S + _MAKE_S_PER_CHAR * len(piece)
        sound += _SOUND_S + _SOUND_S_PER_CHAR * len(piece)
        out.append(piece)
        start = end + 1 if s[end : end + 1] == " " else end
    return out


def later_timeout(piece: str, left: float) -> float:
    """How long to wait for a later piece while ``left`` seconds of sound are still to play.

    One kind of speaker drops sound after a gap, so the other voice takes over before the sound
    runs out. A piece always gets the time it was planned with, as far as the sound lasts.
    """
    planned = _MAKE_S + _MAKE_S_PER_CHAR * len(piece)
    wait = max(min(planned, left + _LATE_S), left - _HANDOVER_S)
    return min(_LATER_TIMEOUT_S, max(_MIN_TIMEOUT_S, wait))


def wav_samples(audio: bytes) -> tuple[int, bytes]:
    """The rate and samples of one WAV; ``ValueError`` unless it is whole, mono and 16 bit."""
    try:
        with wave.open(io.BytesIO(audio)) as wav:
            frames = wav.getnframes()
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or frames < 1:
                raise ValueError("not the expected sound")
            samples = wav.readframes(frames)
            rate = wav.getframerate()
    except (wave.Error, EOFError) as exc:  # a compressed or cut-off file
        raise ValueError("not a WAV file") from exc
    if len(samples) != frames * 2:
        raise ValueError("the sound is cut off")
    return rate, samples


def stream_header(rate: int) -> bytes:
    """The header of a mono 16-bit WAV whose length isn't known yet."""
    unknown = 0xFFFFFFFF
    fmt = struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    return (
        b"RIFF"
        + struct.pack("<I", unknown)
        + b"WAVEfmt "
        + fmt
        + b"data"
        + struct.pack("<I", unknown)
    )


def _data_start(head: bytes) -> int | None:
    """Where the samples begin, or ``None`` while the header hasn't all arrived."""
    if len(head) < 12:
        return None
    if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        raise ValueError("not a WAV stream")
    at = 12
    while len(head) >= at + 8:
        size = struct.unpack_from("<I", head, at + 4)[0]
        if head[at : at + 4] == b"data":
            return at + 8
        at += 8 + size + size % 2
    return None


async def samples_after_header(chunks: AsyncIterable[bytes]) -> AsyncGenerator[bytes]:
    """A WAV stream without its header."""
    head = b""
    started = False
    async for chunk in chunks:
        if not started:
            head += chunk
            start = _data_start(head)
            if start is None:
                if len(head) > _MAX_HEADER_BYTES:
                    raise ValueError("no sound in the WAV header")
                continue
            if start > _MAX_HEADER_BYTES:
                raise ValueError("no sound in the WAV header")
            started = True
            chunk = head[start:]
        if chunk:
            yield chunk
    if not started:
        raise ValueError("no sound in the WAV header")


class Speech:
    """When Lumogis speaks and when the other voice does."""

    def __init__(
        self,
        make: Callable[[str, str | None, float], Awaitable[bytes]],
        find_fallback: Callable[[str], Fallback | None],
        play_fallback: Callable[[Fallback, str, int], AsyncIterable[bytes]],
        on_not_clean: Callable[[], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._make = make
        self._find_fallback = find_fallback
        self._play_fallback = play_fallback
        self._on_not_clean = on_not_clean
        self._clock = clock
        self._paused_until = 0.0
        self._timeouts = 0
        self._warned = False

    def _note(self, failure: SpeakFailed, fallback: Fallback | None) -> None:
        pause = failure.pause
        if failure.reason == TIMEOUT:
            self._timeouts += 1
            pause = self._timeouts > 1
        if pause:
            self._paused_until = self._clock() + _PAUSE_S
        other = fallback.engine if fallback else "no other voice"
        if failure.reason == LANGUAGE:
            _LOGGER.debug("Lumogis doesn't speak this language; %s speaks", other)
        elif not self._warned:
            self._warned = True
            _LOGGER.warning("Lumogis isn't speaking (%s); fallback: %s", failure.reason, other)

    async def audio(self, text: str, language: str) -> AsyncGenerator[bytes]:
        """The answer as one WAV stream; ``SpeakFailed`` only when nothing could speak it."""
        unsaid = pieces(text)
        if not unsaid:
            raise SpeakFailed("there is nothing to say")
        rest = " ".join(text.split())  # what is unsaid, as one text for the other voice
        if not any(c.isalnum() for c in rest):  # only signs, such as an emoji
            yield stream_header(_RATE) + bytes(_RATE // 5)  # a tenth of a second of silence
            return
        fallback = self._find_fallback(language)
        # "Clean": all of it spoken by the voice meant for the language asked for. Anything
        # else must not be found again in Home Assistant's store of finished sound.
        clean = told = False

        def not_clean() -> None:
            nonlocal told
            if not told:
                told = True
                self._on_not_clean()

        try:
            rate: int | None = None
            asked: str | None = language
            sound_ends = 0.0  # when everything passed on so far has been played
            failure: SpeakFailed | None = None
            if not (fallback and self._clock() < self._paused_until):
                while unsaid:
                    wait = _FIRST_TIMEOUT_S
                    if rate is not None:
                        # With nobody to take over, a late piece is better than none.
                        left = sound_ends - self._clock()
                        wait = later_timeout(unsaid[0], left) if fallback else _LATER_TIMEOUT_S
                    try:
                        audio = await self._make(unsaid[0], asked, wait)
                        try:
                            piece_rate, samples = wav_samples(audio)
                        except ValueError:
                            raise SpeakFailed(BAD_ANSWER, pause=True) from None
                        if rate is not None and piece_rate != rate:
                            raise SpeakFailed(BAD_ANSWER, pause=True)
                    except SpeakFailed as exc:
                        if exc.reason == LANGUAGE and fallback is None and asked is not None:
                            asked = None  # with no other voice it reads any language, as Talk does
                            continue
                        failure = exc
                        break
                    self._timeouts = 0
                    sound_ends = max(sound_ends, self._clock()) + len(samples) / 2 / piece_rate
                    if rate is None:
                        rate = piece_rate
                        yield stream_header(rate)
                    yield samples
                    rest = rest[len(unsaid.pop(0)) :].lstrip()
            if failure is not None:
                self._note(failure, fallback)
            elif not unsaid:
                self._warned = False
            clean = not unsaid and asked is not None
            if clean:
                return
            # The other voice is the right one for a language Lumogis doesn't speak, so such a
            # sentence may be kept once it is spoken to its end.
            language_only = failure is not None and failure.reason == LANGUAGE and rate is None
            if not language_only:
                not_clean()
            if not unsaid:
                return
            if fallback is None:
                if rate is None:
                    raise failure or SpeakFailed(BAD_ANSWER)
                return
            out_rate = rate or _RATE
            try:
                stream = self._play_fallback(fallback, rest, out_rate)
                async for samples in samples_after_header(stream):
                    if rate is None:
                        rate = out_rate
                        yield stream_header(rate)
                    yield samples
            except Exception as exc:  # noqa: BLE001 - whatever the other engine raises
                # The type only: the message can hold the text.
                _LOGGER.warning("%s failed too (%s)", fallback.engine, type(exc).__name__)
                language_only = False
            if rate is None:
                raise SpeakFailed("no voice could speak it")
            clean = language_only
        finally:
            if not clean:
                not_clean()
