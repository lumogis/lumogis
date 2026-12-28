# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Local-only classification of incoming mail (LUM-170).

The headline feature of the email connector: every incoming message gets an
**importance score** plus a **category**. This module owns the deterministic
rules (List-Unsubscribe / bulk headers, keywords, known contacts); the order in
which they and the on-box model decide is ``email_sorter.sort_mail``. **Cloud LLM
is never used on email content**: this module also owns the on-box-local guard
(:func:`require_local_model`) that is called
before any LLM call for an ``imap`` signal.
"""

from __future__ import annotations

from dataclasses import dataclass

from services import task_models

DEFAULT_SEED_SLUGS: tuple[str, ...] = (
    "family_personal",
    "admin",
    "updates",
    "promotional_bulk",
    "school",
    "insurance_renewal",
    "bills_finance",
    "other",
)
# Back-compat alias (LUM-170 imports/tests). The live taxonomy is now per-user
# and user-editable (LUM-629); DEFAULT_SEED_SLUGS is only the default fallback.
EMAIL_CATEGORIES: tuple[str, ...] = DEFAULT_SEED_SLUGS
_DEFAULT_TAXONOMY: frozenset[str] = frozenset(DEFAULT_SEED_SLUGS)

# The on-box helpers moved to ``services.task_models`` (LUM-877); re-exported so
# existing imports and seams keep working.
_DEFAULT_LOCAL_HOSTS = task_models._DEFAULT_LOCAL_HOSTS
_email_llm_allowlist = task_models._email_llm_allowlist
_model_is_on_box_local = task_models.is_on_box_local

# Lightweight subject/sender keyword hints — a local, deterministic backstop so
# category is useful even in metadata-only mode (no body, weak LLM signal).
_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("school", ("school", "teacher", "classroom", "homework", "pta", "principal", "daycare")),
    ("insurance_renewal", ("insurance", "policy", "renewal", "premium", "claim", "coverage")),
    ("bills_finance", ("invoice", "bill", "payment", "statement", "receipt", "overdue", "bank")),
)


@dataclass(frozen=True)
class EmailClassification:
    category: str
    importance_score: float
    is_important: bool


def require_local_model(user_id: str | None, *, task: str) -> str | None:
    """Return the model for an email ``task`` iff it is on-box local, else None.

    ``task`` is ``email_classify``, ``email_reply_draft`` or ``email_compose_refine``
    (``services/task_models.py``). Returns ``None`` when the resolved model is a
    cloud or off-box model, including the code default; the caller then skips the
    LLM call entirely (rules-only) and logs ``code=email_body_cloud_blocked``.
    **This is the hard privacy boundary in code.** ``task_models`` keeps the final
    on-box assertion (through its module attribute, so a monkeypatch reaches it).
    """
    return task_models.resolve_on_box_model(task, user_id=user_id)


def _has_bulk_header(headers: dict[str, str]) -> bool:
    lowered = {k.lower(): (v or "") for k, v in (headers or {}).items()}
    if lowered.get("list-unsubscribe"):
        return True
    precedence = lowered.get("precedence", "").lower()
    if precedence in ("bulk", "list", "junk"):
        return True
    if lowered.get("list-id"):
        return True
    return False


def keyword_category(
    title: str, sender: str, taxonomy: frozenset[str] = _DEFAULT_TAXONOMY
) -> str | None:
    """The built-in label whose words the subject or sender carries."""
    hay = f"{title or ''} {sender or ''}".lower()
    for category, words in _CATEGORY_KEYWORDS:
        if category in taxonomy and any(w in hay for w in words):
            return category
    return None


def matching_rule(
    *,
    title: str,
    headers: dict[str, str],
    sender: str,
    taxonomy: frozenset[str] = _DEFAULT_TAXONOMY,
    user_rules: tuple = (),
    body: str = "",
) -> dict | None:
    """The first of the user's rules that fits, among those whose category is in ``taxonomy``."""
    from services.email_taxonomy import match_rule

    for rule in user_rules:
        if rule.get("category") in taxonomy and match_rule(
            rule.get("match") or {}, title=title, headers=headers, sender=sender, body=body
        ):
            return rule
    return None


def classify_rules(
    *,
    title: str,
    headers: dict[str, str],
    sender: str,
    known_contact: bool,
    taxonomy: frozenset[str] = _DEFAULT_TAXONOMY,
    user_rules: tuple = (),
    body: str = "",
) -> str | None:
    """Deterministic, LLM-free first pass. Returns a category or ``None``.

    Precedence (LUM-629): **user-authored rules first** (priority order, already
    filtered to enabled + in-taxonomy), then the built-in confident cases
    (bulk/list → ``promotional_bulk``; subject/sender keyword hint; known
    personal contact → ``family_personal``) — each gated on ``slug in taxonomy``.
    Returns ``None`` when nothing matches.
    """
    rule = matching_rule(
        title=title,
        headers=headers,
        sender=sender,
        taxonomy=taxonomy,
        user_rules=user_rules,
        body=body,
    )
    if rule:
        return rule["category"]

    if _has_bulk_header(headers) and not known_contact and "promotional_bulk" in taxonomy:
        return "promotional_bulk"
    found = keyword_category(title, sender, taxonomy)
    if found:
        return found
    if known_contact and "family_personal" in taxonomy:
        return "family_personal"
    return None


def finalize(
    *,
    category: str,
    llm_data: dict,
    headers: dict[str, str],
    known_contact: bool,
    threshold: float,
) -> EmailClassification:
    """The category ``sort_mail`` chose, with the importance that goes with it.

    ``llm_data`` is ``{}`` when the LLM pass was skipped (cloud/off-box model
    blocked, or no model).
    """
    importance = float(llm_data.get("importance_score", 0.0) or 0.0)
    importance = max(0.0, min(1.0, importance))
    # Cap keyed on the mail *being bulk* (not on the final slug) so bulk mail a
    # user rule routes to a custom label still can't start notifying (LUM-629).
    if _has_bulk_header(headers) and not known_contact:
        importance = min(importance, 0.15)
    if known_contact:
        importance = max(importance, 0.6)
    importance = round(max(0.0, min(1.0, importance)), 4)

    return EmailClassification(
        category=category,
        importance_score=importance,
        is_important=importance >= threshold,
    )
