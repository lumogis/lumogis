# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Text that Postgres can hold, mail headers and text files read as what they are (LUM-1188)."""

from __future__ import annotations

import codecs
import re
import unicodedata
from email.header import Header
from email.header import decode_header
from typing import Any
from typing import TextIO

__all__ = ["WORD_TEXT", "decode_words", "header_text", "open_text", "raw_text", "storable"]

# An encoded word (RFC 2047, "=?utf-8?b?...?="), and a run of them with only space between.
# No repetition inside a repetition: the sender writes these headers.
_ENCODED_WORD = r"=\?[^?\s]{1,60}\?[bBqQ]\?[^?]*\?="
# The text part of one encoded word, without its charset.
WORD_TEXT = re.compile(r"=\?[^?\s]{1,60}\?[bBqQ]\?([^?]*)\?=")
_ENCODED_RUN = re.compile(rf"{_ENCODED_WORD}(?:\s*{_ENCODED_WORD})*")
# decode_header takes quadratic time in the number of words, and the sender writes them.
_MAX_RUN = 10_000
# An encoded word can decode to another one.
_DECODE_ROUNDS = 3
# Characters that turn the reading direction, so a name can read as something else.
_DIRECTION = re.compile("[\u202a-\u202e\u2066-\u2069]")
# How much of a text file is read at once to tell its encoding.
_PIECE = 1024 * 1024
_BROKEN = re.compile("[\udc80-\udcff]")
_WHOLE = re.compile("[^\x00-\x7f\udc80-\udcff]")


def decode_words(text: str) -> str:
    """``text`` with its encoded words as what they say; the rest stays. Never raises.

    Only the words go to ``decode_header``: given the whole text it would mangle any
    non-ASCII letters beside a word.
    """
    return _ENCODED_RUN.sub(_decode_run, text)


def _decode_run(match: re.Match) -> str:
    """One run of encoded words as text, or as written when it can't be decoded."""
    run = match.group(0)
    if len(run) > _MAX_RUN:
        return run
    try:
        # Together, because a character may be split over two words.
        text = "".join(_chunk_text(chunk, charset) for chunk, charset in decode_header(run))
    except Exception:  # noqa: BLE001 - a hostile header must not raise here
        return run
    # Base64 junk is thrown away without an error, which would lose the subject.
    if not text and any(WORD_TEXT.findall(run)):
        return run
    return text


def _chunk_text(chunk: bytes | str, charset: str | None) -> str:
    if isinstance(chunk, str):
        return chunk
    try:
        # "utf-8*en" names a language too (RFC 2231).
        return chunk.decode((charset or "utf-8").split("*")[0], "replace")
    except LookupError:
        return chunk.decode("utf-8")  # an unknown charset: only if it is plainly UTF-8


def raw_text(value: Any) -> str:
    """A header value as text, raw 8-bit bytes read as UTF-8, else Latin-1.

    The mail parser gives a ``Header`` for such a value, and ``str()`` of it loses the bytes.
    """
    if not isinstance(value, Header):
        return str(value)
    data = b"".join(chunk for chunk, _ in decode_header(value))
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def header_text(raw: Any) -> str:
    """A header value as one readable line, safe to store and to send on."""
    text = raw_text(raw)
    for _ in range(_DECODE_ROUNDS):
        line = _one_line(text)
        if line == text:
            break
        text = line
    return text


def _one_line(text: str) -> str:
    """One round of ``header_text``."""
    text = " ".join(text.split())  # unfolds, so that a folded word is whole
    text = unicodedata.normalize("NFC", storable(decode_words(text)))
    text = _DIRECTION.sub("", text)
    # An encoded word can carry a line break, which must not reach a reply's subject.
    text = "".join(" " if unicodedata.category(c) == "Cc" else c for c in text)
    return " ".join(text.split())


def storable(value: Any) -> Any:
    """``value`` made safe for Postgres ``TEXT`` and ``jsonb``. Pure; never raises.

    Both refuse a zero character and half a surrogate pair, and one such character in an
    answer or a source would lose the whole row. Containers are copied (a tuple becomes a
    list, as in JSON); a string that needs no change is returned as it is.
    """
    if isinstance(value, str):
        if "\x00" in value:
            value = value.replace("\x00", "")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            # Through UTF-16 so that two halves streamed apart become their character again.
            value = value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        return value
    if isinstance(value, dict):
        return {storable(k): storable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [storable(v) for v in value]
    return value


def open_text(path, look: int | None = None) -> TextIO:
    """Open a text file for reading, choosing UTF-16, Windows-1252 or UTF-8.

    Windows saves "Unicode" text as UTF-16, which read as UTF-8 gives a zero character
    between all letters; its mark says so. Older Windows programs save Windows-1252,
    which read as UTF-8 loses every umlaut and quote. See ``_is_windows_1252``.
    ``look`` bounds how many bytes are judged, for a reader of the start of a file only.
    """
    with open(path, "rb") as f:
        start = f.read(3)
    if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif start != codecs.BOM_UTF8 and _is_windows_1252(path, look):
        encoding = "cp1252"
    else:
        encoding = "utf-8-sig"
    return open(path, "r", encoding=encoding, errors="ignore")


def _is_windows_1252(path, look: int | None = None) -> bool:
    """True when the file has more bytes that break UTF-8 than whole non-ASCII characters.

    Not "any broken byte": one bad byte would turn a good UTF-8 file into garbage. Not
    "any good character means UTF-8": "ß“" in Windows-1252 is also a valid UTF-8 pair.
    """
    # "surrogateescape" keeps each broken byte as one of U+DC80 to U+DCFF, to be counted.
    decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")
    broken = whole = 0
    with open(path, "rb") as f:
        left = look
        while True:
            piece = f.read(_PIECE if left is None else min(_PIECE, left))
            if left is not None:
                left -= len(piece)
            # A character cut off where the look ends is left undecoded, not counted as broken.
            end = not piece and left != 0
            # Plain ASCII counts for neither, unless a character is half read.
            if piece and piece.isascii() and not decoder.getstate()[0]:
                continue
            text = decoder.decode(piece, final=end)
            broken += len(_BROKEN.findall(text))
            whole += len(_WHOLE.findall(text))
            if not piece:
                return broken > whole
