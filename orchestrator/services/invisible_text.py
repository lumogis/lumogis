# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Invisible-character hygiene (LUM-976).

Text can carry a payload the reader never sees: the Unicode tag block
(U+E0000-E007F) mirrors ASCII, and a run of variation selectors can encode bytes.
:func:`strip_invisible` removes those carriers; :func:`scan_view` gives the form of a
text that rule matching should look at (other format characters such as a
zero-width space removed), so a phrase split by one cannot slip past a regex.

Stdlib only and no Lumogis imports on purpose: ``tool_result_scanner`` imports
``injection_sanitiser`` at module level, so the helper they share cannot live in
either of them without an import cycle, and ``turn_taint`` must stay free of hooks.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import NamedTuple

_log = logging.getLogger(__name__)

INVISIBLE_FORMAT_HIT = "invisible_format_chars"
INVISIBLE_TAGS_REMOVED_HIT = "invisible_tags_removed"


class InvisibleStrip(NamedTuple):
    text: str
    # Format characters (category Cf) left in the text and not on the kept list.
    flagged: int
    # Characters removed from the tag block U+E0000-E007F.
    tags_removed: int


_TAG_FIRST = 0xE0000
_TAG_LAST = 0xE007F
_TAG_CANCEL = 0xE007F
_BLACK_FLAG = 0x1F3F4
# The only three valid (RGI) subdivision flags: England, Scotland, Wales.
_FLAG_SUBDIVISIONS = ("gbeng", "gbsct", "gbwls")
_FLAG_SEQUENCES = frozenset(
    chr(_BLACK_FLAG) + "".join(chr(_TAG_FIRST + ord(c)) for c in sub) + chr(_TAG_CANCEL)
    for sub in _FLAG_SUBDIVISIONS
)
_FLAG_LEN = 7

# Known limit: a run of only ZWJ/ZWNJ can carry bits and is neither stripped nor counted
# (both have real uses in emoji and Persian); flagging long runs is a later decision.
# Format characters with a real use in text: joiners, soft hyphen, and the prepended
# concatenation marks of Arabic, Syriac, Kaithi and Brahmi.
_KEPT_FORMAT = frozenset(
    [0x200C, 0x200D, 0x00AD, 0x06DD, 0x070F, 0x08E2, 0x110BD, 0x110CD, 0x0890, 0x0891]
    + list(range(0x0600, 0x0606))
)

# Conservative pre-check: anything the loop below could act on lies in these ranges,
# so the common case (plain text) costs one regex search.
_CANDIDATES = re.compile(
    "[­؀-؅؜۝܏࢐࢑࣢᠎"
    "​-‏‪-‮⁠-⁯︀-️﻿￹-￻"
    "\U000110bd\U000110cd\U00013430-\U0001343f\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)


def _is_selector(cp: int) -> bool:
    return 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF


def _is_tag(cp: int) -> bool:
    return _TAG_FIRST <= cp <= _TAG_LAST


def _is_flagged_format(ch: str) -> bool:
    cp = ord(ch)
    return cp not in _KEPT_FORMAT and not _is_tag(cp) and unicodedata.category(ch) == "Cf"


def strip_invisible(text: str) -> InvisibleStrip:
    """Remove invisible carriers from *text*; never raises.

    Removed: tag-block characters (except the three valid subdivision flags), variation
    selectors that do not directly follow a base character (a run keeps its first), a
    supplementary selector whose base is not a letter-other (``Lo``) character, and one
    U+FEFF at index 0. Other format characters stay and are only counted, except the
    kept set (ZWJ, ZWNJ, soft hyphen, prepended marks) which is neither stripped nor
    counted. The input object is returned unchanged when nothing is removed.
    """

    try:
        if not isinstance(text, str) or not text or text.isascii():
            return InvisibleStrip(text, 0, 0)
        if _CANDIDATES.search(text) is None:
            return InvisibleStrip(text, 0, 0)

        out: list[str] = []
        flagged = 0
        tags_removed = 0
        removed_any = False
        n = len(text)
        i = 0
        prev_cp = -1  # previous original character; -1 at the start
        while i < n:
            ch = text[i]
            cp = ord(ch)
            if cp == _BLACK_FLAG:
                seq = text[i : i + _FLAG_LEN]
                if seq in _FLAG_SEQUENCES:
                    out.append(seq)
                    prev_cp = _TAG_CANCEL
                    i += _FLAG_LEN
                    continue
                out.append(ch)
            elif _is_tag(cp):
                tags_removed += 1
                removed_any = True
            elif _is_selector(cp):
                base_ok = prev_cp != -1 and not _is_selector(prev_cp) and not _is_tag(prev_cp)
                if base_ok and cp >= 0xE0100:
                    base_ok = unicodedata.category(chr(prev_cp)) == "Lo"
                if base_ok:
                    out.append(ch)
                else:
                    removed_any = True
            elif cp == 0xFEFF and i == 0:
                removed_any = True
            else:
                if _is_flagged_format(ch):
                    flagged += 1
                out.append(ch)
            prev_cp = cp
            i += 1

        if not removed_any:
            return InvisibleStrip(text, flagged, 0)
        return InvisibleStrip("".join(out), flagged, tags_removed)
    except Exception:  # pragma: no cover - defensive; the loop is pure stdlib on str
        _log.debug("strip_invisible failed; text left as it was", exc_info=True)
        return InvisibleStrip(text, 0, 0)


def scan_view(text: str) -> str:
    """*text* with flagged format characters (and tag characters) removed, for matching only."""

    try:
        if not isinstance(text, str) or not text or text.isascii():
            return text
        if _CANDIDATES.search(text) is None:
            return text
        kept = [c for c in text if not _is_flagged_format(c) and not _is_tag(ord(c))]
        if len(kept) == len(text):
            return text
        return "".join(kept)
    except Exception:  # pragma: no cover - defensive
        _log.debug("scan_view failed; text left as it was", exc_info=True)
        return text
