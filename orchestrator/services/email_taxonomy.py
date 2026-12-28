# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""User-editable email category taxonomy + classification rules (LUM-629).

Sparse per-user overlay over a built-in default taxonomy: the absence of a row
for a slug means "use the default". ``is_custom`` / ``is_protected`` are derived
(never stored). Read at runtime by ``email_classifier`` via the ``signal_processor``
call site; edited through the ``/me/email-taxonomy`` + ``/me/email-classification-rules``
routes. Cloud LLM is never involved — this is user config, not email content.

The store mirrors ``services/notifications/preferences.py`` (sparse override rows,
``user_id``-keyed, ``ON CONFLICT`` upsert, per-user settings so ``SCOPE-EXEMPT``).
"""

from __future__ import annotations

import hashlib
import json
import re

from fastapi import HTTPException
from services.text_safety import header_text

import config

# (slug, label) — DEFAULT_SEED taxonomy: the four categories, the built-in labels, and
# ``other`` ("not sure"), the protected floor and always last. This is the (slug,label)
# source of truth for the UI defaults.
DEFAULT_SEED: tuple[tuple[str, str], ...] = (
    ("family_personal", "People"),
    ("admin", "Admin"),
    ("updates", "Updates"),
    ("promotional_bulk", "Offers"),
    ("school", "School"),
    ("insurance_renewal", "Insurance & renewals"),
    ("bills_finance", "Bills & finance"),
    ("other", "Other"),
)
_DEFAULT_SLUGS: tuple[str, ...] = tuple(s for s, _ in DEFAULT_SEED)
_DEFAULT_LABELS: dict[str, str] = {s: lbl for s, lbl in DEFAULT_SEED}
_DEFAULT_ORDER: dict[str, int] = {s: i for i, s in enumerate(_DEFAULT_SLUGS)}
# A label's category; a built-in slug that is not listed is a category itself.
_DEFAULT_PARENTS: dict[str, str] = {
    "school": "admin",
    "insurance_renewal": "admin",
    "bills_finance": "admin",
    "other": "family_personal",
}
# What belongs here, as the sorting model is told. Measured (benchmarks/email_sort_bank.py):
# change these only with a new run.
_DEFAULT_HINTS: dict[str, str] = {
    "family_personal": "private contacts such as family, friends and neighbours, on any topic",
    "admin": (
        "anything with an organisation or business about your own affairs, including a "
        "conversation with a named person who works there: bills, contracts, insurance, "
        "bank, school, doctor, authorities, repairs"
    ),
    "updates": (
        "an automatic message that only lets you know something, such as a delivery, "
        "confirmation, sign-in or reminder"
    ),
    "promotional_bulk": "advertising, promotions and newsletters",
    "school": "from a school or kindergarten: teachers, classes, school fees, school trips",
    "insurance_renewal": "from an insurance company: policy, premium, claim, renewal of a policy",
    "bills_finance": "something about money: invoice, bill, bank, statement, tax, fees, payment",
}
PROTECTED_SLUGS: frozenset[str] = frozenset({"other"})
# Mail nobody is sure about needs a place, so these can't be switched off.
ALWAYS_ON: frozenset[str] = frozenset({"other", "family_personal"})
_PEOPLE = "family_personal"
_NEW_LABEL_PARENT = "admin"

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_MAX_CATEGORIES = 64
_MAX_RULES = 500  # each "always do this" after a move makes one
_MAX_MATCH_LIST = 16
_MAX_MATCH_ENTRY = 128
_MAX_LABEL = 64
_MAX_HINT = 400  # a sentence can be added to a built-in description
_MATCH_FIELDS = frozenset(
    {"sender", "sender_domain", "subject_contains", "body_contains", "bulk_header"}
)


def _err(code: str, message: str = "") -> HTTPException:
    return HTTPException(status_code=422, detail={"code": code, "message": message or code})


# --------------------------------------------------------------------------- #
# Read path (cached)
# --------------------------------------------------------------------------- #
def _effective(overrides: dict[str, dict]) -> list[dict]:
    """The ordered taxonomy: defaults with the user's rows (``{slug: row}``) on top."""
    categories: list[dict] = []
    for slug in [*_DEFAULT_SLUGS, *(s for s in overrides if s not in _DEFAULT_ORDER)]:
        ov = overrides.get(slug) or {}
        is_custom = slug not in _DEFAULT_ORDER
        parent = _DEFAULT_PARENTS.get(slug, "")
        if is_custom:
            parent = _NEW_LABEL_PARENT if ov.get("parent") is None else ov["parent"]
        elif parent and slug not in PROTECTED_SLUGS and ov.get("parent"):
            parent = ov["parent"]  # a built-in label that was moved
        categories.append(
            {
                "slug": slug,
                "label": ov.get("label") or _DEFAULT_LABELS.get(slug, slug),
                "enabled": slug in ALWAYS_ON or bool(ov.get("enabled", True)),
                "is_custom": is_custom,
                "is_protected": slug in PROTECTED_SLUGS,
                "sort": int(ov.get("sort") or 0),
                "parent": parent,
                "hint": ov.get("hint") or _DEFAULT_HINTS.get(slug, ""),
            }
        )

    # A label whose category is gone (a hand-edited import) belongs to Admin.
    known = {c["slug"] for c in categories if not c["parent"]}
    for c in categories:
        if c["parent"] and c["parent"] not in known:
            c["parent"] = _NEW_LABEL_PARENT

    # Stable order: sort asc, then default order, then slug asc (tie-break).
    categories.sort(key=lambda c: (c["sort"], _DEFAULT_ORDER.get(c["slug"], 10_000), c["slug"]))
    return categories


def _enabled_in(categories: list[dict]) -> frozenset[str]:
    """What is on: a label is on when it and its category are."""
    on = {c["slug"] for c in categories if c["enabled"]}
    return (
        frozenset(
            c["slug"]
            for c in categories
            if c["slug"] in on and (not c["parent"] or c["parent"] in on)
        )
        | PROTECTED_SLUGS
    )


def defaults() -> list[dict]:
    """The built-in taxonomy, for when the user's own can't be read."""
    return _effective({})


def _build_cache(user_id: str) -> dict:
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: email_category_taxonomy is per-user settings (no scope column).
    rows = ms.fetch_all(
        "SELECT slug, label, enabled, sort, parent, hint FROM email_category_taxonomy "
        "WHERE user_id = %s",
        (user_id,),
    )
    overrides = {r["slug"]: dict(r) for r in (rows or [])}
    categories = _effective(overrides)
    enabled = _enabled_in(categories)

    # SCOPE-EXEMPT: email_classification_rule is per-user settings (no scope column).
    rule_rows = ms.fetch_all(
        "SELECT rule_id, priority, match, category, enabled "
        "FROM email_classification_rule WHERE user_id = %s ORDER BY priority ASC, rule_id ASC",
        (user_id,),
    )
    rules: list[dict] = []
    for r in rule_rows or []:
        match = r["match"] if isinstance(r["match"], dict) else {}
        rules.append(
            {
                "rule_id": r["rule_id"],
                "priority": int(r["priority"]),
                "match": match,
                "category": r["category"],
                "enabled": bool(r["enabled"]),
            }
        )

    return {
        "categories": categories,
        "enabled": enabled,
        "rules": rules,
        "stored": {slug: (r.get("parent"), r.get("hint")) for slug, r in overrides.items()},
    }


def _cached(user_id: str) -> dict:
    hit = config.get_email_taxonomy_cache(user_id)
    if hit is not None:
        return hit
    built = _build_cache(user_id)
    config.set_email_taxonomy_cache(user_id, built)
    return built


def load_taxonomy(user_id: str) -> list[dict]:
    """Effective ordered categories (defaults merged with overrides + customs)."""
    return list(_cached(user_id)["categories"])


def label_map(user_id: str) -> dict[str, str]:
    """``{slug: label}`` for a user's effective taxonomy (LUM-632).

    Resolves a signal's category slug to its human label via the **owner's**
    taxonomy for cross-user display on household-shared signals. Reuses the
    per-user LUM-629 cache (warm = a dict comprehension over cached categories;
    cold = the two ``_build_cache`` queries). Defaults are always present — even
    a since-disabled default resolves to its label; a deleted-custom slug is
    simply absent, and callers fall back to the raw slug.
    """
    return {c["slug"]: c["label"] for c in _cached(user_id)["categories"]}


def enabled_slugs(user_id: str) -> frozenset[str]:
    """Slugs the classifier may emit — always contains the protected ``other``."""
    return _cached(user_id)["enabled"]


def category_of(user_id: str, slug: str) -> str:
    """The category a slug belongs to. An unknown slug counts as People, like ``other``."""
    for c in _cached(user_id)["categories"]:
        if c["slug"] == slug:
            return c["parent"] or slug
    return _PEOPLE


def members(user_id: str, category: str) -> frozenset[str]:
    """The category and its enabled labels. Never ``other``: nobody chose that mail."""
    data = _cached(user_id)
    return (
        frozenset(
            {category}
            | {
                c["slug"]
                for c in data["categories"]
                if c["parent"] == category and c["slug"] in data["enabled"]
            }
        )
        - PROTECTED_SLUGS
    )


def load_rules(user_id: str) -> list[dict]:
    """Enabled rules whose category is currently enabled, priority asc."""
    data = _cached(user_id)
    enabled = data["enabled"]
    return [r for r in data["rules"] if r["enabled"] and r["category"] in enabled]


# --------------------------------------------------------------------------- #
# Matcher (deterministic, no LLM) — used by classifier and reclassify
# --------------------------------------------------------------------------- #
def _extract_domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].strip().lower() if "@" in addr else ""


def _rule_word(word: str) -> str:
    """A subject word of a rule, readable if it was copied from a still encoded subject."""
    if "=?" not in word:
        return word
    # Cleaned as a stored title is. An empty word would match every mail.
    return header_text(word) or word


def match_rule(
    match: dict, *, title: str, headers: dict[str, str], sender: str, body: str = ""
) -> bool:
    """AND across present fields, OR within a list, all case-insensitive.

    Missing inputs (no headers/sender/body at reclassify or on metadata mail)
    make sender/domain/bulk/body conditions simply fail to match, so such a rule
    is effectively skipped there. ``body`` is the extracted plain-text body
    (LUM-630) — present only for full-ingested mail.
    """
    active = False
    subject = (title or "").lower()
    sender = (sender or "").lower()
    body_l = (body or "").lower()

    subj = [_rule_word(s).lower() for s in (match.get("subject_contains") or []) if s]
    if subj:
        active = True
        if not any(kw in subject for kw in subj):
            return False

    body_kw = [b.lower() for b in (match.get("body_contains") or []) if b]
    if body_kw:
        active = True
        if not any(kw in body_l for kw in body_kw):
            return False

    senders = [s.lower() for s in (match.get("sender") or []) if s]
    if senders:
        active = True
        if sender not in senders:
            return False

    domains = [d.lower() for d in (match.get("sender_domain") or []) if d]
    if domains:
        active = True
        dom = _extract_domain(sender)
        if not dom or not any(dom == d or dom.endswith("." + d) for d in domains):
            return False

    if match.get("bulk_header"):
        active = True
        from services.email_classifier import _has_bulk_header

        if not _has_bulk_header(headers or {}):
            return False

    return active  # empty match (no active condition) never matches


# --------------------------------------------------------------------------- #
# Write path
# --------------------------------------------------------------------------- #
def _validate_slug(slug: str) -> None:
    if not _SLUG_RE.match(slug or ""):
        raise _err("bad_slug", "slug must match ^[a-z][a-z0-9_]{0,31}$")


def _validate_match(match: dict) -> None:
    extra = set(match or {}) - _MATCH_FIELDS
    if extra:
        raise _err("bad_match_field", f"unknown match field(s): {sorted(extra)}")
    active = False
    for field in ("sender", "sender_domain", "subject_contains", "body_contains"):
        vals = match.get(field) or []
        if not isinstance(vals, list):
            raise _err("bad_match_field", f"{field} must be a list")
        if vals:
            active = True
        if len(vals) > _MAX_MATCH_LIST:
            raise _err("match_too_large", f"{field} exceeds {_MAX_MATCH_LIST} entries")
        for v in vals:
            if not isinstance(v, str) or len(v) > _MAX_MATCH_ENTRY:
                raise _err("match_too_large", f"{field} entry too long")
    if match.get("bulk_header"):
        active = True
    if not active:
        raise _err("rule_empty_match", "a rule must have at least one condition")


def put_taxonomy(user_id: str, patch) -> list[dict]:
    """Apply a taxonomy patch; sweep disabled/deleted slugs out of the mail in one txn."""
    ms = config.get_metadata_store()
    existing = {c["slug"]: c for c in load_taxonomy(user_id)}
    stored = _cached(user_id)["stored"]

    deletes = set(patch.deletes)
    for slug in patch.deletes:
        _validate_slug(slug)
        if slug in _DEFAULT_ORDER:
            raise _err("cannot_delete_default", slug)

    seen: set[str] = set()
    upserts: list[tuple] = []
    switched_off: set[str] = set()

    for item in patch.categories:
        slug = item.slug
        _validate_slug(slug)
        if slug in seen:
            raise _err("duplicate_slug", slug)
        seen.add(slug)
        is_default = slug in _DEFAULT_ORDER
        protected = slug in PROTECTED_SLUGS
        cur = existing.get(slug)
        if protected and (
            item.label is not None
            or item.enabled is False
            or item.parent not in (None, cur["parent"])
        ):
            raise _err("protected_category", f"{slug} cannot be renamed, disabled, or deleted")
        if slug in ALWAYS_ON and item.enabled is False:
            raise _err("protected_category", f"{slug} cannot be disabled")
        # A category stays a category and a label a label; only a label can move.
        if item.parent is not None and (cur or is_default):
            if bool(item.parent) != bool(cur["parent"]):
                raise _err("kind_fixed", slug)
        # Resolve final values (partial-patch: None keeps current).
        label = item.label if item.label is not None else (cur["label"] if cur else None)
        if not is_default and label is None:
            raise _err("label_required", f"custom category {slug} needs a label")
        if label is not None:
            label = label.strip()
            if not label:
                raise _err("empty_label", slug)
            if len(label) > _MAX_LABEL:
                raise _err("label_too_long", slug)
        label = label if label is not None else _DEFAULT_LABELS.get(slug, slug)
        enabled = item.enabled if item.enabled is not None else (cur["enabled"] if cur else True)
        sort = item.sort if item.sort is not None else (cur["sort"] if cur else 0)
        parent, hint = stored.get(slug, (None, None))
        if item.parent is not None:
            parent = item.parent
        if item.hint is not None:
            hint = item.hint.strip()
            if len(hint) > _MAX_HINT:
                raise _err("hint_too_long", slug)
            # Saving the built-in words back keeps the default.
            hint = None if hint in ("", _DEFAULT_HINTS.get(slug)) else hint
        if item.enabled is False:
            switched_off.add(slug)
        upserts.append((user_id, slug, label, bool(enabled), int(sort), parent, hint))

    # The taxonomy as it will be.
    rows = {
        slug: {
            "label": c["label"],
            "enabled": c["enabled"],
            "sort": c["sort"],
            "parent": stored.get(slug, (None, None))[0],
        }
        for slug, c in existing.items()
    }
    for _uid, slug, label, enabled, sort, parent, _hint in upserts:
        rows[slug] = {"label": label, "enabled": enabled, "sort": sort, "parent": parent}
    for slug in deletes:
        rows.pop(slug, None)

    # Post-patch effective category count (existing + adds − deletes).
    if len(rows) > _MAX_CATEGORIES:
        raise _err("too_many_categories", f"max {_MAX_CATEGORIES}")

    categories = {slug for slug, c in existing.items() if not c["parent"]}
    categories |= {u[1] for u in upserts if u[5] == ""}
    categories -= deletes
    for _uid, slug, *_rest, parent, _hint in upserts:
        if parent and parent not in categories:
            raise _err("unknown_parent", parent)

    after = {c["slug"]: c for c in _effective(rows)}
    # A category leaves only once no label in it is still on.
    for slug, cur in existing.items():
        removed = slug in deletes
        if cur["parent"] or not (removed or (slug in switched_off and cur["enabled"])):
            continue
        # ``after`` already files a label of a removed category under Admin, so ask the rows.
        if any(
            c["enabled"] and slug in (c["parent"], rows.get(s, {}).get("parent"))
            for s, c in after.items()
        ):
            raise _err("category_has_labels", slug)

    was_on = _enabled_in(list(existing.values()))
    now_on = _enabled_in(list(after.values()))
    gone = (was_on - now_on) | deletes | switched_off

    with ms.transaction():
        for uid, slug, label, enabled, sort, parent, hint in upserts:
            ms.execute(
                "INSERT INTO email_category_taxonomy "
                "(user_id, slug, label, enabled, sort, parent, hint, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, NOW()) "
                "ON CONFLICT (user_id, slug) DO UPDATE SET "
                "label = EXCLUDED.label, enabled = EXCLUDED.enabled, sort = EXCLUDED.sort, "
                "parent = EXCLUDED.parent, hint = EXCLUDED.hint, updated_at = NOW()",
                (uid, slug, label, enabled, sort, parent, hint),
            )
        for slug in patch.deletes:
            # SCOPE-EXEMPT: email_category_taxonomy is per-user settings (no scope column).
            ms.execute(
                "DELETE FROM email_category_taxonomy WHERE user_id = %s AND slug = %s",
                (user_id, slug),
            )
            # Its folders stay in the mailboxes; an open question about one goes.
            # SCOPE-EXEMPT: the caller's own settings rows.
            ms.execute(
                "DELETE FROM email_mailbox_folder WHERE user_id = %s AND slug = %s",
                (user_id, slug),
            )
            # Its switched-off labels move to Admin.
            # SCOPE-EXEMPT: the caller's own settings rows.
            ms.execute(
                "UPDATE email_category_taxonomy SET parent = %s, updated_at = NOW() "
                "WHERE user_id = %s AND parent = %s",
                (_NEW_LABEL_PARENT, user_id, slug),
            )
        for slug in sorted(gone):
            # A label's mail falls back to its category, a category's to "not sure".
            parent = (after.get(slug) or existing.get(slug) or {}).get("parent")
            _sweep_slug(ms, user_id, slug, parent if parent in now_on else "other")

    config.invalidate_email_taxonomy_cache(user_id)
    return load_taxonomy(user_id)


def put_rules(user_id: str, rules) -> list[dict]:
    """Full-replace the user's rule set."""
    ms = config.get_metadata_store()
    # Validate the category against ALL known slugs (enabled OR disabled), not
    # just enabled ones: dead rules (category_disabled) are intentionally kept
    # and the web does a full-replace PUT, so re-submitting a rule whose category
    # is currently disabled must NOT 422. The classify path (load_rules) already
    # skips rules whose category is disabled.
    known = {c["slug"] for c in load_taxonomy(user_id)}
    if len(rules) > _MAX_RULES:
        raise _err("too_many_rules", f"max {_MAX_RULES}")
    seen: set[str] = set()
    prepared: list[tuple] = []
    for r in rules:
        if not r.rule_id or r.rule_id in seen:
            raise _err("duplicate_rule_id", r.rule_id)
        seen.add(r.rule_id)
        match = r.match.model_dump() if hasattr(r.match, "model_dump") else dict(r.match)
        _validate_match(match)
        if r.category not in known:
            raise _err("rule_unknown_category", r.category)
        prepared.append((user_id, r.rule_id, int(r.priority), match, r.category, bool(r.enabled)))

    with ms.transaction():
        # SCOPE-EXEMPT: email_classification_rule is per-user settings (no scope column).
        ms.execute("DELETE FROM email_classification_rule WHERE user_id = %s", (user_id,))
        for uid, rid, prio, match, cat, en in prepared:
            ms.execute(
                "INSERT INTO email_classification_rule "
                "(user_id, rule_id, priority, match, category, enabled, updated_at) "
                "VALUES (%s, %s, %s, %s::jsonb, %s, %s, NOW())",
                (uid, rid, prio, json.dumps(match), cat, en),
            )
    config.invalidate_email_taxonomy_cache(user_id)
    return list_rules(user_id)


# Both before what the page writes (50, 100); an address before its company.
_SENDER_PRIORITY = {"sender": -20, "sender_domain": -10}
_SENDER_AND_WORDS = -30  # before a rule for the sender alone
_WORDS_PRIORITY = 50  # as the page writes


def can_rule(value: str) -> bool:
    """Whether an address or domain fits in a rule."""
    return bool(value) and len(value) <= _MAX_MATCH_ENTRY


def add_sender_rule(
    user_id: str, *, sender: str = "", domain: str = "", slug: str, by_move: bool = True
) -> str:
    """Always sort this address, or everyone at this domain, to ``slug``. One rule per
    address or domain: a new decision replaces the old. ``by_move=False``: said in words or
    made by hand, so the page doesn't say it was made by a move."""
    field = "sender" if sender else "sender_domain"
    value = (sender or domain).strip().lower()
    if not can_rule(value) or (field == "sender" and "@" not in value):
        raise _err("no_rule_possible")
    kind = "sender" if sender else "domain"
    prefix = "moved_" if by_move else "own_"
    rule_id = prefix + hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()[:12]
    ms = config.get_metadata_store()
    with ms.transaction():
        # SCOPE-EXEMPT: email_classification_rule is per-user settings (no scope column).
        rows = ms.fetch_all(
            "SELECT rule_id, match FROM email_classification_rule WHERE user_id = %s "
            "AND rule_id <> %s",
            (user_id, rule_id),
        )
        left = len(rows or [])
        for row in rows or []:
            left -= _take_out(ms, user_id, row, field, value)
        if left >= _MAX_RULES:
            raise _err("too_many_rules", f"max {_MAX_RULES}")
        _upsert_rule(ms, user_id, rule_id, _SENDER_PRIORITY[field], {field: [value]}, slug)
    config.invalidate_email_taxonomy_cache(user_id)
    return rule_id


def clean_match(match: dict) -> dict:
    """The conditions that say something, trimmed, addresses and domains in lower case.
    422 if none is left or one is too large."""
    out: dict = {}
    for field, values in (match or {}).items():
        if isinstance(values, list):
            values = [v.strip() for v in values if isinstance(v, str) and v.strip()]
            if field in _SENDER_PRIORITY:
                values = [v.lower() for v in values]
            values = list(dict.fromkeys(values))
        if values:
            out[field] = values
    _validate_match(out)
    return out


def add_rule(user_id: str, *, match: dict, slug: str) -> list[str]:
    """Add what the user said or typed as rules, leaving the others; the ids of those made.

    Senders alone become one rule per address or company. Anything else is one rule,
    split if it names both addresses and domains, which would otherwise both have to hold.
    """
    match = clean_match(match)
    if slug == "other" or slug not in enabled_slugs(user_id):
        raise _err("unknown_category", slug)
    senders = {f: match.pop(f) for f in _SENDER_PRIORITY if f in match}
    ms = config.get_metadata_store()
    with ms.transaction():
        if not match:
            return [
                add_sender_rule(
                    user_id,
                    slug=slug,
                    by_move=False,
                    **{"sender" if field == "sender" else "domain": value},
                )
                for field, values in senders.items()
                for value in values
            ]
        parts = [{**match, f: v} for f, v in senders.items()] or [match]
        priority = _SENDER_AND_WORDS if senders else _WORDS_PRIORITY
        ids = [_put_own_rule(ms, user_id, part, slug, priority) for part in parts]
    config.invalidate_email_taxonomy_cache(user_id)
    return ids


def _condition(match: dict) -> dict:
    """What a rule asks for, whatever the order and case it was written in."""
    return {
        f: sorted({str(v).strip().lower() for v in vs}) if isinstance(vs, list) else vs
        for f, vs in match.items()
        if vs
    }


def _put_own_rule(ms, user_id: str, match: dict, slug: str, priority: int) -> str:
    """The same condition said twice is one rule; the newer place wins."""
    same = _condition(match)
    rule_id = "own_" + hashlib.sha256(json.dumps(same, sort_keys=True).encode()).hexdigest()[:12]
    # SCOPE-EXEMPT: email_classification_rule is per-user settings (no scope column).
    others = ms.fetch_all(
        "SELECT rule_id, match FROM email_classification_rule WHERE user_id = %s AND rule_id <> %s",
        (user_id, rule_id),
    )
    left = len(others or [])
    for row in others or []:
        # The same condition made elsewhere would keep the old place as a further label.
        if isinstance(row["match"], dict) and _condition(row["match"]) == same:
            # SCOPE-EXEMPT: the caller's own settings row.
            ms.execute(
                "DELETE FROM email_classification_rule WHERE user_id = %s AND rule_id = %s",
                (user_id, row["rule_id"]),
            )
            left -= 1
    if left >= _MAX_RULES:
        raise _err("too_many_rules", f"max {_MAX_RULES}")
    _upsert_rule(ms, user_id, rule_id, priority, match, slug)
    return rule_id


def _upsert_rule(ms, user_id: str, rule_id: str, priority: int, match: dict, slug: str) -> None:
    ms.execute(
        "INSERT INTO email_classification_rule "
        "(user_id, rule_id, priority, match, category, enabled, updated_at) "
        "VALUES (%s, %s, %s, %s::jsonb, %s, TRUE, NOW()) "
        "ON CONFLICT (user_id, rule_id) DO UPDATE SET match = EXCLUDED.match, "
        "category = EXCLUDED.category, priority = EXCLUDED.priority, enabled = TRUE, "
        "updated_at = NOW()",
        (user_id, rule_id, priority, json.dumps(match), slug),
    )


def _take_out(ms, user_id: str, row: dict, field: str, value: str) -> int:
    """Take ``value`` out of a rule that only lists such values, else the old place would
    come back as a further label. Returns 1 if the rule is gone."""
    match = row["match"] if isinstance(row["match"], dict) else {}
    values = match.get(field) or []
    kept = [v for v in values if str(v).strip().lower() != value]
    if len(kept) == len(values) or any(v for k, v in match.items() if k != field):
        return 0
    if kept:
        # SCOPE-EXEMPT: the caller's own settings row.
        ms.execute(
            "UPDATE email_classification_rule SET match = %s::jsonb, updated_at = NOW() "
            "WHERE user_id = %s AND rule_id = %s",
            (json.dumps({**match, field: kept}), user_id, row["rule_id"]),
        )
        return 0
    # SCOPE-EXEMPT: the caller's own settings row.
    ms.execute(
        "DELETE FROM email_classification_rule WHERE user_id = %s AND rule_id = %s",
        (user_id, row["rule_id"]),
    )
    return 1


def switch_rule(user_id: str, rule_id: str, enabled: bool) -> bool:
    """Turn one rule on or off; False if the user has no such rule."""
    # SCOPE-EXEMPT: email_classification_rule is per-user settings (no scope column).
    row = config.get_metadata_store().fetch_one(
        "UPDATE email_classification_rule SET enabled = %s, updated_at = NOW() "
        "WHERE user_id = %s AND rule_id = %s RETURNING rule_id",
        (enabled, user_id, rule_id),
    )
    config.invalidate_email_taxonomy_cache(user_id)
    return row is not None


def list_rules(user_id: str) -> list[dict]:
    """All stored rules (including disabled/dead) with ``category_disabled`` flags."""
    ms = config.get_metadata_store()
    enabled = enabled_slugs(user_id)
    # SCOPE-EXEMPT: email_classification_rule is per-user settings (no scope column).
    rows = ms.fetch_all(
        "SELECT rule_id, priority, match, category, enabled "
        "FROM email_classification_rule WHERE user_id = %s ORDER BY priority ASC, rule_id ASC",
        (user_id,),
    )
    out: list[dict] = []
    for r in rows or []:
        match = r["match"] if isinstance(r["match"], dict) else {}
        out.append(
            {
                "rule_id": r["rule_id"],
                "priority": int(r["priority"]),
                "match": match,
                "category": r["category"],
                "enabled": bool(r["enabled"]),
                "category_disabled": r["category"] not in enabled,
            }
        )
    return out


# --------------------------------------------------------------------------- #
# Reclassify + sweep (imap-scoped; signals.source_id is TEXT, sources.id is UUID)
# --------------------------------------------------------------------------- #
# SCOPE-EXEMPT: `sources` is scope-less (plan §2.10) and this subquery restricts
# reclassify to the caller's OWN imap sources — owner-scoped, not a household read.
_IMAP_SOURCE_SUBQUERY = (
    "source_id IN (SELECT id::text FROM sources WHERE user_id = %s AND source_type = 'imap')"
)


def _sweep_slug(ms, user_id: str, slug: str, target: str) -> None:
    if slug == "other":
        return
    # SCOPE-EXEMPT: owner-only sweep of the caller's own imap signals (user_id +
    # own-source subquery); the scope column governs cross-household read visibility,
    # not this owner-scoped reclassify write.
    ms.execute(
        "UPDATE signals SET category = %s "
        f"WHERE user_id = %s AND category = %s AND {_IMAP_SOURCE_SUBQUERY}",
        (target, user_id, slug, user_id),
    )
    # SCOPE-EXEMPT: the same rows of the caller's own mailboxes.
    ms.execute(
        "UPDATE signals SET extra_labels = array_remove(extra_labels, %s) "
        f"WHERE user_id = %s AND %s = ANY(extra_labels) AND {_IMAP_SOURCE_SUBQUERY}",
        (slug, user_id, slug, user_id),
    )


def reclassify(user_id: str, slug: str) -> dict:
    """Subject-only re-evaluation of the user's imap signals in ``slug``.

    No LLM, no headers/sender (transient). Only moves a signal when the
    deterministic matcher returns a *different, positive* slug — never drains
    unmatched signals into ``other``.
    """
    if slug not in enabled_slugs(user_id):
        raise HTTPException(status_code=404, detail={"code": "unknown_category", "message": slug})

    from services import email_classifier

    ms = config.get_metadata_store()
    taxonomy = enabled_slugs(user_id)
    rules = load_rules(user_id)
    # SCOPE-EXEMPT: reads only the caller's own imap signals (user_id + own-source
    # subquery) for owner-scoped reclassification, not a household-visibility read.
    # Not the mail the user put there.
    rows = ms.fetch_all(
        "SELECT signal_id, title FROM signals "
        f"WHERE user_id = %s AND category = %s AND NOT sorted_by_user AND {_IMAP_SOURCE_SUBQUERY}",
        (user_id, slug, user_id),
    )
    scanned = len(rows or [])
    movers: dict[str, list[str]] = {}
    failed = 0
    for row in rows or []:
        try:
            new = email_classifier.classify_rules(
                title=row["title"] or "",
                headers={},
                sender="",
                known_contact=False,
                taxonomy=taxonomy,
                user_rules=rules,
                body="",  # body not persisted — body rules never reclassify (LUM-630)
            )
        except Exception:
            failed += 1
            continue
        if new and new != slug and new in taxonomy:
            movers.setdefault(new, []).append(row["signal_id"])

    moved = 0
    for target, ids in movers.items():
        try:
            # SCOPE-EXEMPT: owner-scoped write — moves only the caller's own signals
            # (user_id) whose ids were gathered from the own-source read above.
            ms.execute(
                "UPDATE signals SET category = %s, sort_rule_id = NULL "
                "WHERE user_id = %s AND signal_id = ANY(%s)",
                (target, user_id, ids),
            )
            moved += len(ids)
        except Exception:
            failed += len(ids)
    return {"slug": slug, "scanned": scanned, "moved": moved, "failed": failed}
