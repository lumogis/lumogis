# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Heuristic entity quality scoring — Pass 1 of the KG Quality Pipeline.

Scores each extracted entity on five signals and routes it into one of three
tiers based on configurable thresholds:

  extraction_quality < ENTITY_QUALITY_LOWER            → discard
  ENTITY_QUALITY_LOWER <= extraction_quality < UPPER   → staged (is_staged=True)
  extraction_quality >= ENTITY_QUALITY_UPPER           → normal (is_staged=False)

A name that is only a calendar expression (``is_calendar_expression``) is
discarded before scoring, in code rather than the per-install stop list, so it
reaches every install (LUM-1007).

Caller: services/entities.py store_entities() — this is the only call site.
"""

import logging
import re

from models.entities import ExtractedEntity
from services.entity_name_rules import tidy_name

import config

_log = logging.getLogger(__name__)

# Leading determiners that significantly lower the quality of an entity name.
_DETERMINERS = frozenset({"the", "a", "an", "this", "that", "these", "those"})

# Sentence-initial capital: first token only is title-case and length > 1
_RE_WORD = re.compile(r"\S+")


# ---------------------------------------------------------------------------
# Calendar expressions (LUM-1007): months, weekdays, seasons, school terms,
# quarters and dates are never entries. A fixed rule in code (English and
# German), not the per-install stop list, so every install gets it.
# ---------------------------------------------------------------------------

_MONTHS_FULL = (
    "january february march april may june july august september october november december "
    "januar jänner februar märz maerz mai juni juli oktober dezember"
).split()
_MONTHS_ABBR = "jan feb mar apr jun jul aug sep sept oct nov dec mär mrz okt dez".split()
_MONTHS = frozenset(_MONTHS_FULL) | frozenset(_MONTHS_ABBR)
_WEEKDAYS = frozenset(
    "monday tuesday wednesday thursday friday saturday sunday "
    "montag dienstag mittwoch donnerstag freitag samstag sonnabend sonntag".split()
)
_WEEKDAYS_ABBR = "mon tue tues wed thu thur thurs fri sat sun mo di mi do fr sa so".split()
_SEASONS = frozenset("spring summer autumn fall winter frühling frühjahr sommer herbst".split())
# Bare words kept when the model types the entity PERSON (given names, surnames).
_NAME_LIKE = frozenset(
    "april may june august march mai juni juli jan jun "
    "summer autumn winter sommer herbst morgen".split()
)
_RELATIVE = frozenset(
    "today tonight tomorrow yesterday weekend heute morgen gestern übermorgen vorgestern "
    "wochenende".split()
)


def _alt(words) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_M = rf"(?:(?:{_alt(_MONTHS_FULL)})|(?:{_alt(_MONTHS_ABBR)})\.?)"
_D = r"\d{1,2}(?:st|nd|rd|th|\.)?"
_Y = r"(?:\d{4}|'\d{2})"
_P1 = rf"(?:{_D}\s+(?:of\s+)?)?{_M}(?:\s+{_D})?(?:,?\s+{_Y})?"
_SEASON_RE = _alt(_SEASONS)
_TERMISH = r"(?:half[\s-]?)?(?:term|semester|trimester)"
_SCHOOL_YEAR = r"(?:19|20)\d{2}\s*[/-]\s*\d{2,4}"

_CALENDAR_PATTERNS = [
    re.compile(p)
    for p in (
        # P1 month date
        _P1,
        # W weekday (abbreviations only before a date)
        rf"(?:{_alt(_WEEKDAYS)})(?:,?\s+{_P1})?",
        rf"(?:{_alt(_WEEKDAYS_ABBR)})\.?,?\s+{_P1}",
        # S season / school term
        rf"(?:(?:{_SEASON_RE}|michaelmas|lent|easter|trinity|first|second|third|fourth"
        rf"|1st|2nd|3rd|4th)\s*)?(?:half[\s-]?)?(?:term|semester|trimester)"
        rf"(?:\s+(?:\d|{_Y}|one|two|three|four))?",
        rf"(?:{_SEASON_RE})(?:\s+{_Y})?",
        r"(?:term|semester|trimester|quartal)\s+\d",
        rf"(?:wintersemester|sommersemester|schuljahr|halbjahr)(?:\s+(?:{_Y}|{_SCHOOL_YEAR}))?",
        r"\d\.?\s*(?:halbjahr|quartal|trimester|semester)",
        r"half[\s-]?term|halfterm",
        # Q quarter
        rf"(?:q[1-4]|quarter\s+[1-4]|[1-4](?:st|nd|rd|th)\s+quarter)(?:\s+{_Y})?",
        # N numeric
        r"(?:19|20)\d{2}-(?:0?[1-9]|1[0-2])(?:-(?:0?[1-9]|[12]\d|3[01]))?",
        r"(?:0?[1-9]|[12]\d|3[01])[./-](?:0?[1-9]|1[0-2])[./-](?:\d{4}|\d{2})",
        r"(?:19|20)\d{2}",
        _SCHOOL_YEAR,
        # R relative
        rf"(?:{_alt(_RELATIVE)})",
        rf"(?:next|last|this|coming|nächste[nrs]?|letzte[nrs]?|diese[nrs]?|kommende[nrs]?)\s+"
        rf"(?:week|month|year|term|weekend|woche|monat|jahr|wochenende|{_alt(_WEEKDAYS)}"
        rf"|{_alt(_MONTHS_FULL)}|{_SEASON_RE})",
    )
]


def _norm_calendar(text: str) -> str:
    t = tidy_name(text).lower().rstrip(".,")
    t = t.replace("–", "-").replace("—", "-").replace("’", "'").replace("‘", "'")
    if t.startswith("the "):
        t = t[4:]
    return t


def is_calendar_expression(name: str, entity_type: str | None) -> bool:
    """True when ``name`` is only a calendar expression (English or German).

    Month (± day, year), weekday, season, school term or semester phrase,
    quarter, date-shaped string, school year or relative date. A bare name-like
    month or season ("May", "June", "Summer", "Herbst", "Morgen") is kept when
    ``entity_type`` is ``PERSON``. Pure; never raises on a ``str`` (empty → False).
    """
    if not isinstance(name, str) or len(name) > 80:
        return False
    t = _norm_calendar(name)
    if not t:
        return False
    if t in _NAME_LIKE and (entity_type or "").strip().upper() == "PERSON":
        return False
    return any(p.fullmatch(t) for p in _CALENDAR_PATTERNS)


# ---------------------------------------------------------------------------
# Signal sub-scorers
# ---------------------------------------------------------------------------


def _score_stop_absence(name_lower: str) -> float:
    """1.0 if name is not in the stop set; else 0.0."""
    stop_set = config.get_stop_entity_set()
    return 0.0 if name_lower in stop_set else 1.0


def _score_capitalisation(name: str) -> float:
    """1.0 any non-first token is title-case or ALLCAPS; 0.5 only first-token cap; 0.2 all lower."""
    tokens = _RE_WORD.findall(name)
    if not tokens:
        return 0.2

    def _is_title_or_allcaps(tok: str) -> bool:
        if len(tok) < 2:
            return False
        return tok[0].isupper() and (tok.isupper() or tok[0].isupper() and tok[1:].islower())

    # Check tokens beyond the first (any strong capitalisation signal beyond sentence start)
    if len(tokens) >= 2:
        for tok in tokens[1:]:
            if len(tok) >= 2 and (tok[0].isupper()):
                return 1.0

    # Single-token or only first token is capitalised
    if _is_title_or_allcaps(tokens[0]):
        return 0.5

    return 0.2


def _score_determiner_absence(name: str) -> float:
    """1.0 if name does NOT start with a leading determiner; 0.35 if it does."""
    tokens = _RE_WORD.findall(name)
    if not tokens:
        return 1.0
    first = tokens[0].lower()
    return 0.35 if first in _DETERMINERS else 1.0


def _score_length_sanity(name: str) -> float:
    """1.0 for 2 <= len <= 120 and not pure digits; else scale toward 0."""
    stripped = name.strip()
    length = len(stripped)
    if length < 2:
        return 0.0
    if stripped.isdigit():
        return 0.0
    if length > 120:
        # Linearly decay from 1.0 at 120 to 0 at 240+
        return max(0.0, 1.0 - (length - 120) / 120)
    return 1.0


def _score_multi_token(name: str) -> float:
    """1.0 if >= 2 whitespace-separated tokens; 0.6 otherwise."""
    return 1.0 if len(name.split()) >= 2 else 0.6


# ---------------------------------------------------------------------------
# Composite scorer
# ---------------------------------------------------------------------------

_WEIGHTS = (
    (0.35, _score_stop_absence),
    (0.25, _score_capitalisation),
    (0.15, _score_determiner_absence),
    (0.15, _score_length_sanity),
    (0.10, _score_multi_token),
)

# Sanity check: weights must sum to 1.0
assert abs(sum(w for w, _ in _WEIGHTS) - 1.0) < 1e-9, "Quality signal weights must sum to 1.0"


def _compute_quality(name: str) -> float:
    """Return extraction_quality in [0, 1] for a single entity name.

    Stop list membership hard-clamps the score to 0.0: a phrase in the stop list
    is always discarded regardless of other signal values.  This preserves the
    semantic intent of the stop list (hard exclusion) while keeping the weighted
    formula for all other entities.
    """
    name_lower = name.lower().strip()
    # Stop list is a hard gate: any match → score = 0.0 (always discard).
    if not _score_stop_absence(name_lower):
        return 0.0
    score = 0.35  # stop_absence weight * 1.0 (confirmed not in stop list)
    score += 0.25 * _score_capitalisation(name)
    score += 0.15 * _score_determiner_absence(name)
    score += 0.15 * _score_length_sanity(name)
    score += 0.10 * _score_multi_token(name)
    return max(0.0, min(1.0, score))


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def score_and_filter_entities(
    entities: list[ExtractedEntity],
    user_id: str,
) -> tuple[list[ExtractedEntity], int]:
    """Score each entity and route to discard / staged / normal tier.

    Returns (kept_entities, discarded_count).
    Each kept entity has extraction_quality and is_staged set in-memory.
    The original list is not mutated; new attribute values are set on each object.
    """
    lower_threshold = config.get_entity_quality_lower()
    upper_threshold = config.get_entity_quality_upper()
    fail_open = config.get_entity_quality_fail_open()

    # Check stop list mtime once per call (O(1) on the hot path)
    config.get_stop_entity_set()

    try:
        kept: list[ExtractedEntity] = []
        discarded = 0

        for entity in entities:
            if is_calendar_expression(entity.name, entity.entity_type):
                discarded += 1
                continue
            entity.aliases = [
                a for a in entity.aliases if not is_calendar_expression(a, entity.entity_type)
            ]
            quality = _compute_quality(entity.name)
            if quality < lower_threshold:
                discarded += 1
                continue
            entity.extraction_quality = quality  # type: ignore[attr-defined]
            entity.is_staged = quality < upper_threshold  # type: ignore[attr-defined]
            kept.append(entity)

        return kept, discarded

    except Exception:
        if fail_open:
            _log.warning(
                "entity_quality: scorer raised an exception for user=%s — "
                "returning original entity list unchanged (ENTITY_QUALITY_FAIL_OPEN=true)",
                user_id,
                exc_info=True,
            )
            for entity in entities:
                entity.extraction_quality = None  # type: ignore[attr-defined]
                entity.is_staged = None  # type: ignore[attr-defined]
            return entities, 0
        else:
            _log.error(
                "entity_quality: scorer raised an exception for user=%s — "
                "discarding entire batch (ENTITY_QUALITY_FAIL_OPEN=false)",
                user_id,
                exc_info=True,
            )
            return [], len(entities)
