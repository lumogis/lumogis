# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Clean a model's text before parsing it as JSON.

Small local models often wrap a JSON answer in a markdown code fence
(```json … ```) even when the prompt asks for bare JSON. Every caller that
parses model JSON goes through :func:`strip_code_fence` so the fence is handled
in one place: four call sites used to carry their own copy, and the one that
lacked it (session summaries) stored the raw fenced text as History titles.

:func:`json_values` is the lenient-parse step of ``services.structured_output`` (LUM-975), which
every JSON-producing model task now goes through.
"""

from __future__ import annotations

import json
import re
from typing import Any


def strip_code_fence(text: str) -> str:
    """Return ``text`` stripped, without any markdown code-fence lines.

    Only acts when the stripped text starts with a fence; any line starting with
    three backticks is then dropped. Text without a leading fence is returned
    stripped and otherwise unchanged.
    """
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = "\n".join(line for line in raw.splitlines() if not line.startswith("```"))
    return raw


_TRAILING_COMMA = re.compile(r",\s*([\]}])")


def parse_json_list(text: str) -> list | None:
    """Parse a model's JSON array, forgiving the slips small models make.

    Tries, in order: the text as is (after :func:`strip_code_fence`); the span
    from the first ``[`` to the last ``]`` (prose before or after the array);
    that span without trailing commas. Returns the list, or ``None`` when none
    of these is a JSON array, so the caller can ask again.
    """
    raw = strip_code_fence(text)
    candidates = [raw]
    start, end = raw.find("["), raw.rfind("]")
    if 0 <= start < end:
        span = raw[start : end + 1]
        candidates += [span, _TRAILING_COMMA.sub(r"\1", span)]
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, list):
            return data
    return None


def _decode_forgiving(decoder: json.JSONDecoder, raw: str, i: int) -> tuple[Any, int]:
    """``raw_decode`` at ``i``; failing that, once more with trailing commas forgiven.

    The end offset returned is always an index into ``raw``, even when the second try ran
    on a copy with commas removed. Raises ``ValueError`` when neither parses.
    """
    try:
        return decoder.raw_decode(raw, i)
    except ValueError:
        pass
    rest = raw[i:]
    pieces: list[str] = []
    removed: list[tuple[int, int]] = []  # (index in the fixed copy, characters removed there)
    last = fixed_len = 0
    for m in _TRAILING_COMMA.finditer(rest):
        pieces.append(rest[last : m.start()])
        fixed_len += m.start() - last
        removed.append((fixed_len, m.end() - m.start() - 1))
        pieces.append(m.group(1))
        fixed_len += 1
        last = m.end()
    if not removed:
        raise ValueError("no trailing comma to forgive")
    pieces.append(rest[last:])
    value, end = decoder.raw_decode("".join(pieces), 0)
    return value, i + end + sum(n for pos, n in removed if pos < end)


def _scan_values(
    raw: str,
    start: int,
    *,
    openers: str = "{[",
    max_starts: int | None = None,
    forgive_commas: bool = False,
) -> list[Any]:
    """Every top-level JSON value in ``raw`` from ``start`` on, in text order.

    At each character in ``openers`` try ``raw_decode``; a value that parses is kept and the
    scan resumes after its end (so nested values are never candidates on their own), a failure
    advances one character. ``max_starts`` bounds the attempts. Never raises: a value too deep
    for the decoder (``RecursionError``) counts as a failure.
    """
    decoder = json.JSONDecoder()
    found: list[Any] = []
    attempts = 0
    n = len(raw)
    i = start
    while i < n:
        if raw[i] not in openers:
            i += 1
            continue
        if max_starts is not None and attempts >= max_starts:
            break
        attempts += 1
        try:
            if forgive_commas:
                value, end = _decode_forgiving(decoder, raw, i)
            else:
                value, end = decoder.raw_decode(raw, i)
        except (ValueError, RecursionError):
            i += 1
            continue
        found.append(value)
        i = max(end, i + 1)
    return found


def json_values(text: str, *, max_chars: int = 64_000, max_starts: int = 256) -> list[Any]:
    """Every top-level JSON object or array in the reply, in text order (LUM-975).

    Prose before, between and after the JSON is skipped. Values nested in another value are
    not returned on their own. Only the last ``max_chars`` characters are read and at most
    ``max_starts`` decode attempts are made, so a hostile reply costs a bounded amount.
    Trailing commas are forgiven. Never raises.
    """
    raw = strip_code_fence(text)[-max_chars:]
    return _scan_values(raw, 0, max_starts=max_starts, forgive_commas=True)


def salvage_json_array_items(text: str) -> list[dict]:
    """Every well-formed object inside the reply's JSON array, in order, or ``[]``.

    For a reply that :func:`parse_json_list` rejects. A small local model often gets
    a long array right except for one item (a ``'`` closing a ``"`` string, a key
    with no value, ``None``, a ``//`` comment), and that one slip makes the whole
    array unparseable. From the first ``[`` on (a reply with no array salvages
    nothing, as before), each ``{`` is tried as the start of an object; an object
    that parses is kept whole (nested objects included) and scanning resumes after
    it, so one broken item costs only itself. Trailing commas are forgiven first.
    """
    raw = _TRAILING_COMMA.sub(r"\1", strip_code_fence(text))
    start = raw.find("[")
    if start == -1:
        return []
    return [v for v in _scan_values(raw, start, openers="{") if isinstance(v, dict)]
