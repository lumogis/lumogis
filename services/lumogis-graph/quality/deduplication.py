# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# VENDORED FROM orchestrator/services/deduplication.py — DO NOT EDIT BY HAND.
# Run `make sync-vendored` after changing the canonical Core copy.
"""Duplicate search: which of a member's entries may be the same? It only asks.

A plain rule compares names. Two entries become a question in ``review_queue``
when their names have the same words, sound the same, or differ by one typing
mistake, or when one name is another name of the other entry. Nothing is merged
here: a person decides. A pair waits once (a unique index, migration 126), and a
pair answered "Different" is not asked again.

The rule is tested on lists of names in ``tests/duplicate_names.py``. Extend
those lists first when it asks too much or misses a pair.

Interrupted runs (process killed mid-job): the row stays with finished_at IS
NULL. The next scheduled run starts fresh; nothing is resumed.

Public interface:
  run_deduplication_job(user_id, run_id=None) -> dict
    Never raises.  Returns partial summary on exception.
  same_name_reason(name_a, name_b, kind_a, kind_b) / find_duplicates(entities)
    The rule itself; no I/O.
  relation_members(ms) / entity_members(ms) -> list[str] | None
    Which members the weekly quality job works for.
  dedup_run_in_progress(ms) / latest_dedup_summary(ms)
    Household-wide read side of deduplication_runs (job-status, trigger guards).
  start_dedup_runs(ms, members) / close_unfinished_runs(ms, run_ids, reason)
    A batch owner pre-creates one run row per member and closes leftovers in `finally`.
"""

import logging
import re
import time
import unicodedata
from datetime import timedelta
from itertools import combinations

import psycopg2.errors

import config

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# An unfinished deduplication_runs row older than this no longer counts as "a run is in
# progress" (a process killed mid-run leaves its row open for good).
_RUN_STALE_AFTER_HOURS = 6
# job-status sums each member's latest finished run, but only those within this many hours
# of the newest one, so a card shows what the last batch did, not runs weeks apart.
_SUMMARY_BATCH_HOURS = 24


# ---------------------------------------------------------------------------
# The name rule (pure, no I/O)
# ---------------------------------------------------------------------------

# Left out before names are compared.
_TITLES = frozenset("mr mrs ms miss dr prof professor sir herr frau hr fr dipl ing".split())
_COMPANY_FORMS = frozenset(
    "pty ltd limited inc incorporated llc plc corp corporation co company "
    "gmbh ag kg ug ohg ev".split()
)
_PLAIN_LETTERS = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "æ": "ae", "œ": "oe"})
# Applied in order. "S" and "C" keep sh, sch and ch out of the c=k step.
_SOUNDS = (
    ("ph", "f"),
    ("th", "t"),
    ("ck", "k"),
    ("sch", "S"),
    ("sh", "S"),
    ("ch", "C"),
    ("c", "k"),
    ("C", "ch"),
    ("S", "sh"),
    ("y", "i"),
    ("ei", "ai"),
)


def _name_words(name: str | None, kind: str | None) -> tuple[str, ...]:
    """The words of a name, folded so that spelling variants compare equal."""
    text = name or ""
    if kind == "PERSON" and text.count(",") == 1:  # "Lind, Sara"
        last, first = text.split(",")
        text = f"{first} {last}"
    text = unicodedata.normalize("NFKC", text).casefold().translate(_PLAIN_LETTERS)
    # Accents only: the marks of Japanese, Hindi and others stay.
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not "\u0300" <= c <= "\u036f")
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"([aou])e", r"\1", text)  # Mueller = Müller = Muller
    text = re.sub(r"['’`´]", "", text)
    text = re.sub(r"\b(?:\w\.){2,}", lambda m: m.group().replace(".", ""), text)  # e.V. -> ev
    # "+", "#" and "&" stay: C, C++ and C# are three things.
    text = "".join(
        " " if unicodedata.category(c)[0] in "PSZC" and c not in "+#&" else c for c in text
    )
    return tuple(text.split())


def _split_extras(words: tuple[str, ...], kind: str | None):
    """``(core words, extras)``: titles and initials of a person, a company's legal form."""
    if kind == "PERSON":
        extras = {w for w in words if w in _TITLES or (len(w) == 1 and w.isalpha())}
    elif kind == "ORG":
        extras = {w for w in words if w in _COMPANY_FORMS}
    else:
        extras = set()
    core = tuple(w for w in words if w not in extras)
    return (core, frozenset(extras)) if core else (words, frozenset())


def _sound(word: str) -> str:
    """How a word sounds, roughly. Vowels at the end stay: Paul is not Paula."""
    if not (word.isascii() and word.isalpha()):
        return word
    for written, sounded in _SOUNDS:
        word = word.replace(written, sounded)
    word = re.sub(r"(?<=[aeiou])h(?![aeiou])", "", word)
    return re.sub(r"(.)\1+", r"\1", word)


def _one_typo(a: str, b: str) -> bool:
    """One letter added, missing or changed, or two neighbours swapped."""
    if a == b:
        return False
    while a and b and a[0] == b[0]:
        a, b = a[1:], b[1:]
    while a and b and a[-1] == b[-1]:
        a, b = a[:-1], b[:-1]
    return (len(a) <= 1 and len(b) <= 1) or (len(a) == 2 and a == b[::-1])


def _typo_positions(core: tuple[str, ...], kind: str | None) -> list[int]:
    """Words in which one wrong letter may count as a typing mistake."""
    if sum(map(len, core)) > 200:  # no real name; its lookup keys would fill the memory
        return []
    # One ordinary word needs 8 letters: water and waiter are not the same.
    shortest = 5 if len(core) > 1 else 8
    if kind == "PERSON":
        # Only the family name: one letter in a first name makes another person.
        places = [len(core) - 1] if len(core) > 1 else []
    else:
        places = range(len(core))
    return [i for i in places if len(core[i]) >= shortest and core[i].isalpha()]


def _numbers(words: tuple[str, ...]) -> list[str]:
    return [w for w in words if any(c.isdigit() for c in w)]


def same_name_reason(
    name_a: str | None, name_b: str | None, kind_a: str | None, kind_b: str | None
) -> str | None:
    """Why two names may mean the same entry, or None.

    Returns ``"same_name"``, ``"sounds_alike"`` or ``"typo"``.
    """
    a, b = _name_words(name_a, kind_a), _name_words(name_b, kind_b)
    if not a or not b:
        return None
    if kind_a != kind_b:
        return "same_name" if a == b else None
    if _numbers(a) != _numbers(b):
        return None
    if sorted(a) == sorted(b) or "".join(a) == "".join(b):
        return "same_name"
    core_a, extras_a = _split_extras(a, kind_a)
    core_b, extras_b = _split_extras(b, kind_a)
    if not (extras_a <= extras_b or extras_b <= extras_a):
        return None  # Herr Meier / Frau Meier
    if sorted(core_a) == sorted(core_b):
        return "same_name"
    if len(core_a) != len(core_b):
        return None
    if kind_a in ("PERSON", "ORG") and sorted(map(_sound, core_a)) == sorted(map(_sound, core_b)):
        return "sounds_alike"
    differ = [i for i in range(len(core_a)) if core_a[i] != core_b[i]]
    if len(differ) != 1:
        return None
    i = differ[0]
    if (
        i in _typo_positions(core_a, kind_a)
        and i in _typo_positions(core_b, kind_a)
        and core_a[i][0] == core_b[i][0]
        and _one_typo(core_a[i], core_b[i])
    ):
        return "typo"
    return None


def _lookup_keys(name: str | None, kind: str | None) -> set[tuple]:
    """Two names that ``same_name_reason`` accepts share at least one of these keys."""
    words = _name_words(name, kind)
    if not words:
        return set()
    core, _ = _split_extras(words, kind)
    keys = {
        ("joined", "".join(words)),
        ("words", *sorted(words)),
        ("core", *sorted(core)),
        ("sound", *sorted(map(_sound, core))),
    }
    for i in _typo_positions(core, kind):
        word = core[i]
        for variant in {word} | {word[:p] + word[p + 1 :] for p in range(len(word))}:
            keys.add(("typo", i, *core[:i], variant, *core[i + 1 :]))
    return keys


def find_duplicates(entities: list[dict]) -> list[tuple[str, str, str]]:
    """``(id_a, id_b, reason)`` for every pair that may be the same, with id_a < id_b.

    Only names that share a lookup key are compared. ``reason`` is one of
    ``same_name_reason``'s, or ``"other_name"``.
    """
    by_id = {str(e["entity_id"]): e for e in entities}
    buckets: dict[tuple, set[str]] = {}  # not split by kind: same name, other kind
    names: dict[tuple, set[str]] = {}
    for eid, e in by_id.items():
        for key in _lookup_keys(e["name"], e["entity_type"]):
            buckets.setdefault(key, set()).add(eid)
        words = _name_words(e["name"], e["entity_type"])
        names.setdefault((e["entity_type"], words), set()).add(eid)

    found: dict[tuple[str, str], str] = {}
    for a, b in {p for ids in buckets.values() for p in combinations(sorted(ids), 2)}:
        e_a, e_b = by_id[a], by_id[b]
        reason = same_name_reason(e_a["name"], e_b["name"], e_a["entity_type"], e_b["entity_type"])
        if reason:
            found[(a, b)] = reason

    for eid, e in by_id.items():
        for other in e.get("aliases") or []:
            words = _name_words(other, e["entity_type"])
            if not words:
                continue
            for hit in names.get((e["entity_type"], words), ()):
                if hit != eid:
                    found.setdefault(tuple(sorted((eid, hit))), "other_name")
    return sorted((a, b, reason) for (a, b), reason in found.items())


# ---------------------------------------------------------------------------
# Deduplication run lifecycle
# ---------------------------------------------------------------------------


def _insert_run(ms, user_id: str) -> str:
    """Insert a deduplication_runs row and return the run_id."""
    row = ms.fetch_one(
        "INSERT INTO deduplication_runs (user_id) VALUES (%s) RETURNING run_id",
        (user_id,),
    )
    return str(row["run_id"])


# `auto_merged` and the table `dedup_candidates` have no writer any more. They stay for
# old readers, exports and backups; drop them when the export format next changes.
def _update_run(
    ms,
    run_id: str,
    *,
    candidate_count: int,
    auto_merged: int,
    queued_for_review: int,
    known_distinct: int,
    error_message: str | None = None,
) -> None:
    ms.execute(
        "UPDATE deduplication_runs SET "
        "  finished_at       = NOW(), "
        "  candidate_count   = %s, "
        "  auto_merged       = %s, "
        "  queued_for_review = %s, "
        "  known_distinct    = %s, "
        "  error_message     = %s "
        "WHERE run_id = %s",
        (candidate_count, auto_merged, queued_for_review, known_distinct, error_message, run_id),
    )


def _update_run_error(ms, run_id: str, error_message: str) -> None:
    try:
        ms.execute(
            "UPDATE deduplication_runs SET finished_at = NOW(), error_message = %s "
            "WHERE run_id = %s",
            (error_message, run_id),
        )
    except Exception:
        _log.exception("dedup: failed to update run error for run_id=%s", run_id)


def dedup_run_in_progress(ms) -> bool:
    """True when any member has an unfinished run younger than the stale window.

    Household-wide on purpose: one run at a time across both processes (Core and the
    lumogis-graph service both write deduplication_runs). Raises on a DB error; callers
    decide (routes answer 500, job-status logs a warning). A restart mid-batch leaves
    its rows unfinished, so the weekly-check trigger answers 409 until they pass the
    stale window.
    The scheduler path does not consult this; see run_weekly_quality_job.
    """
    # ADMIN-BYPASS: household-wide "is a run in flight" check; returns a boolean only.
    row = ms.fetch_one(
        "SELECT run_id FROM deduplication_runs "
        "WHERE finished_at IS NULL AND started_at > NOW() - INTERVAL '1 hour' * %s LIMIT 1",
        (_RUN_STALE_AFTER_HOURS,),
    )
    return row is not None


def latest_dedup_summary(ms) -> dict:
    """Sum of each member's latest finished run, restricted to the latest batch.

    A failed run (finished_at set, NULL counts) is that member's latest run and adds 0;
    ``last_failed`` is True when any run of the batch wrote an ``error_message``.
    Runs finished more than _SUMMARY_BATCH_HOURS before the newest one drop out.
    """
    # ADMIN-BYPASS: household-wide counts only, no entity content or names.
    rows = ms.fetch_all(
        "SELECT DISTINCT ON (user_id) user_id, finished_at, auto_merged, "
        "queued_for_review, candidate_count, error_message "
        "FROM deduplication_runs WHERE finished_at IS NOT NULL "
        "ORDER BY user_id, finished_at DESC"
    )
    if not rows:
        return {
            "last_run": None,
            "last_auto_merged": None,
            "last_queued_for_review": None,
            "last_candidate_count": None,
            "last_failed": False,
        }
    newest = max(r["finished_at"] for r in rows)
    cutoff = newest - timedelta(hours=_SUMMARY_BATCH_HOURS)
    batch = [r for r in rows if r["finished_at"] >= cutoff]
    return {
        "last_run": newest.isoformat(),
        "last_auto_merged": sum(r["auto_merged"] or 0 for r in batch),
        "last_queued_for_review": sum(r["queued_for_review"] or 0 for r in batch),
        "last_candidate_count": sum(r["candidate_count"] or 0 for r in batch),
        "last_failed": any(r.get("error_message") is not None for r in batch),
    }


def start_dedup_runs(ms, members: list[str]) -> list[str]:
    """Insert one unfinished run row per member in one statement; return run ids in order.

    All rows or none (a single INSERT). ``members`` must be non-empty and distinct.
    Raises RuntimeError when the rows returned do not cover every member.
    """
    if not members:
        raise ValueError("start_dedup_runs needs at least one member")
    # SCOPE-EXEMPT: writes a run-ledger row per member; no entity rows are read.
    rows = ms.fetch_all(
        "INSERT INTO deduplication_runs (user_id) SELECT unnest(%s::text[]) "
        "RETURNING run_id, user_id",
        (list(members),),
    )
    by_member = {str(r["user_id"]): str(r["run_id"]) for r in rows}
    missing = [m for m in members if m not in by_member]
    if missing:
        raise RuntimeError(
            f"deduplication_runs insert returned no row for {len(missing)} member(s)"
        )
    return [by_member[m] for m in members]


def close_unfinished_runs(ms, run_ids: list[str], reason: str) -> None:
    """Finish any of these rows that are still unfinished, recording ``reason``.

    Called in a ``finally`` by both batch owners so a batch that stops early never leaves
    its rows open. Swallows and logs a DB error (the stale window is the backstop).
    """
    if not run_ids:
        return
    try:
        ms.execute(
            "UPDATE deduplication_runs SET finished_at = NOW(), error_message = %s "
            "WHERE run_id = ANY(%s::uuid[]) AND finished_at IS NULL",
            (reason, list(run_ids)),
        )
    except Exception:
        _log.warning("dedup: could not close unfinished runs %s", run_ids, exc_info=True)


# ---------------------------------------------------------------------------
# Which members does the quality job work for?
# ---------------------------------------------------------------------------

# SCOPE-EXEMPT: the job checks each current member's own rows; owners no longer in users
# (deleted members) are skipped; with sign-in off users is empty and every owner counts.
_RELATION_MEMBERS_SQL = (
    "SELECT DISTINCT r.user_id FROM entity_relations r "
    "WHERE NOT EXISTS (SELECT 1 FROM users) OR r.user_id IN (SELECT id FROM users) "
    "ORDER BY r.user_id"
)
# SCOPE-EXEMPT: same rule as above; only a member's personal entries count (shared
# projections keep the publisher's user_id but are derived rows).
_ENTITY_MEMBERS_SQL = (
    "SELECT DISTINCT e.user_id FROM entities e "
    "WHERE e.scope = 'personal' "
    "AND (NOT EXISTS (SELECT 1 FROM users) OR e.user_id IN (SELECT id FROM users)) "
    "ORDER BY e.user_id"
)


def _live_members(ms, sql: str) -> list[str] | None:
    """Run one of the two fixed member queries above.

    Returns the member ids, ``["default"]`` when there are none, or ``None`` on error
    (logged at ERROR). Callers pass only the module constants; nothing is interpolated.
    """
    try:
        rows = ms.fetch_all(sql)
    except Exception:
        _log.error("dedup: could not list members", exc_info=True)
        return None
    return [str(r["user_id"]) for r in rows] or ["default"]


def relation_members(ms) -> list[str] | None:
    """Current members who own at least one relation (edge scoring)."""
    return _live_members(ms, _RELATION_MEMBERS_SQL)


def entity_members(ms) -> list[str] | None:
    """Current members who own at least one personal entry (orphan, alias, dedup)."""
    return _live_members(ms, _ENTITY_MEMBERS_SQL)


# ---------------------------------------------------------------------------
# Winner selection
# ---------------------------------------------------------------------------


def _select_winner(e_a: dict, e_b: dict) -> tuple[str, str]:
    """Return (winner_id, loser_id).

    Higher mention_count wins.  Tie-break: lower UUID string (lexicographic).
    """
    mc_a = e_a.get("mention_count") or 0
    mc_b = e_b.get("mention_count") or 0
    id_a = str(e_a["entity_id"])
    id_b = str(e_b["entity_id"])
    if mc_a > mc_b:
        return id_a, id_b
    if mc_b > mc_a:
        return id_b, id_a
    # tie-break: lower UUID string wins
    if id_a <= id_b:
        return id_a, id_b
    return id_b, id_a


# ---------------------------------------------------------------------------
# Asking
# ---------------------------------------------------------------------------


def _ask(ms, user_id: str, e_a: dict, e_b: dict, reason: str) -> bool:
    """Put one pair into the review queue. True when a new question was added.

    Candidate a is the entry that stays if the question is answered "same".
    """
    stays, goes = _select_winner(e_a, e_b)
    try:
        # SCOPE-EXEMPT: known_distinct_entity_pairs is per member (no scope column).
        # NOT EXISTS: "Different" may have been answered since the pairs were read.
        # The conflict target keeps a clashing id an error instead of a lost question.
        row = ms.fetch_one(
            "INSERT INTO review_queue (candidate_a_id, candidate_b_id, reason, user_id) "
            "SELECT %s::uuid, %s::uuid, %s, %s WHERE NOT EXISTS ("
            "SELECT 1 FROM known_distinct_entity_pairs WHERE user_id = %s "
            "AND entity_id_a = LEAST(%s::uuid, %s::uuid) "
            "AND entity_id_b = GREATEST(%s::uuid, %s::uuid)) "
            "ON CONFLICT (LEAST(candidate_a_id, candidate_b_id), "
            "GREATEST(candidate_a_id, candidate_b_id)) DO NOTHING RETURNING id",
            (stays, goes, f"duplicate_search:{reason}", user_id, user_id, stays, goes, stays, goes),
        )
    except psycopg2.errors.ForeignKeyViolation:
        # The member merged or deleted one of the two while the search ran.
        _log.debug("dedup: entry gone before asking a=%s b=%s", stays, goes)
        return False
    return row is not None


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------


def run_deduplication_job(user_id: str = "default", run_id: str | None = None) -> dict:
    """Search one member's personal entries for duplicates and ask about them.

    Returns {run_id, candidate_count, auto_merged, queued_for_review, duration_ms}, plus
    ``failed: True`` on the exception path. ``candidate_count`` counts the pairs found that
    were not answered "Different", ``queued_for_review`` the questions newly added, and
    ``auto_merged`` is always 0 (nothing merges by itself; kept for old readers).
    Never raises — logs ERROR on exception, updates run row, returns partial summary.

    ``run_id`` is a row a batch owner pre-created with start_dedup_runs; this run then
    skips the insert and finishes that row. Matrix:
      - run_id given, success      → summary["run_id"] == run_id; row finished by _update_run
      - run_id given, failure      → summary["run_id"] == run_id, failed; row finished by
                                     _update_run_error
      - run_id absent, insert fails → summary["run_id"] is None, failed; no row to finish
      - run_id absent, failure after the insert → summary["run_id"] is the new id, failed;
                                     row finished by _update_run_error
    """
    t0 = time.monotonic()
    ms = config.get_metadata_store()

    summary: dict = {
        "run_id": run_id,
        "candidate_count": 0,
        "auto_merged": 0,
        "queued_for_review": 0,
        "duration_ms": 0,
    }

    try:
        if run_id is None:
            run_id = _insert_run(ms, user_id)
            summary["run_id"] = run_id
        _log.info("dedup: run started run_id=%s user_id=%s", run_id, user_id)

        # SCOPE-EXEMPT: review_queue is per member. Old backups and member exports can
        # bring the old search's questions back.
        ms.execute(
            "DELETE FROM review_queue WHERE user_id = %s AND reason LIKE %s",
            (user_id, "Splink dedup prob=%"),
        )

        # SCOPE-EXEMPT: the search is personal-scope-only and per member; shared and
        # system projections are derived rows and are never asked about.
        entity_rows = ms.fetch_all(
            "SELECT entity_id, name, entity_type, aliases, mention_count "
            "FROM entities "
            "WHERE user_id = %s AND is_staged = FALSE AND scope = 'personal'",
            (user_id,),
        )
        entity_map: dict[str, dict] = {str(r["entity_id"]): r for r in entity_rows}

        # SCOPE-EXEMPT: `known_distinct_entity_pairs` has no `scope` column; per-user
        # filtering is the correct visibility model for this table.
        distinct_rows = ms.fetch_all(
            "SELECT entity_id_a, entity_id_b FROM known_distinct_entity_pairs WHERE user_id = %s",
            (user_id,),
        )
        known_distinct = {(str(r["entity_id_a"]), str(r["entity_id_b"])) for r in distinct_rows}

        pairs = [
            (a, b, reason)
            for a, b, reason in find_duplicates(list(entity_map.values()))
            if (a, b) not in known_distinct
        ]
        queued = sum(
            _ask(ms, user_id, entity_map[a], entity_map[b], reason) for a, b, reason in pairs
        )

        _update_run(
            ms,
            run_id,
            candidate_count=len(pairs),
            auto_merged=0,
            queued_for_review=queued,
            known_distinct=len(known_distinct),
        )

        duration_ms = int((time.monotonic() - t0) * 1000)
        summary.update(
            {"candidate_count": len(pairs), "queued_for_review": queued, "duration_ms": duration_ms}
        )

        _log.info(
            "component=deduplication run_id=%s user_id=%s entities=%d candidate_count=%d "
            "queued_for_review=%d duration_ms=%d",
            run_id,
            user_id,
            len(entity_map),
            len(pairs),
            queued,
            duration_ms,
        )

    except Exception as exc:
        error_msg = str(exc) or type(exc).__name__
        _log.error(
            "dedup: run failed run_id=%s user_id=%s: %s",
            run_id,
            user_id,
            error_msg,
            exc_info=True,
        )
        if run_id:
            _update_run_error(ms, run_id, error_msg[:1000])
        summary["failed"] = True
        summary["duration_ms"] = int((time.monotonic() - t0) * 1000)

    return summary
