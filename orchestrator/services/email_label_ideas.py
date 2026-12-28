# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Labels that are missing: suggested from a ready list of household topics and from
companies that write a lot.

The mail check asks the on-box model which topic an unsorted mail is about and keeps the
answer on the mail; :func:`suggestions` counts them when the page asks. A mail never makes
a label or a rule. :data:`IDEAS` is also part of the sorting question (``email_sorter``):
change it only with a new run of ``benchmarks/email_sort_bank.py``.
"""

from __future__ import annotations

import logging
import re
import time
from typing import NamedTuple

from fastapi import HTTPException
from services.injection_sanitiser import neutralize_wrapper_breakout_literals

import config
from services import email_classifier
from services import email_moves
from services import email_sorter
from services import email_taxonomy
from services import local_llm_task

_log = logging.getLogger(__name__)


class Idea(NamedTuple):
    key: str
    name: str
    category: str
    about: str
    # Also an answer when a mail is sorted. Not for topics about bills, tax or renewals:
    # those took mail away from the built-in labels (17 of 26 right instead of 21).
    sorting: bool = False


IDEAS: tuple[Idea, ...] = (
    Idea("home", "Home", "admin", "tradespeople, repairs, rent", True),
    Idea("health", "Health", "admin", "doctors, dentists, hospital, pharmacy, test results", True),
    Idea("car", "Car", "admin", "car, garage, registration, licence, parking, fines"),
    Idea("taxes", "Taxes", "admin", "tax office, accountant, tax return"),
    Idea("pets", "Pets", "admin", "vet, pet food, animals", True),
    Idea("parcels", "Parcels", "updates", "parcels and deliveries"),
    Idea("library", "Library", "updates", "library books"),
    Idea("clubs", "Clubs and sport", "admin", "clubs, training, teams, choir, church", True),
    Idea("travel", "Travel", "admin", "flights, hotels, tickets, bookings", True),
    Idea("work", "Work", "admin", "job, employer, payslip", True),
    Idea("shopping", "Shopping", "updates", "orders and shops"),
    Idea("phone", "Phone and internet", "admin", "mobile phone, internet provider"),
)
_BY_KEY = {i.key: i for i in IDEAS}
_QUESTION = (
    "Sort one email into exactly one topic.\n"
    + "\n".join(f"{i.name}: {i.about}" for i in IDEAS)
    + "\nnone: it does not clearly belong to any of the others\n\n"
    "Answer with the topic name only."
)
_NAMES = {i.name.lower(): i.key for i in IDEAS} | {"none": ""}

# Mail that isn't sorted further than this.
_UNSORTED = ("other", "admin")
_DAYS = 90
_PER_CHECK = 5
_SECONDS = 30.0
_TOPIC_MAILS = 5
_COMPANY_MAILS = 20
_FULL_LABEL = 100
_FULL_SHARE = 0.8
_MAX_SUGGESTIONS = 5
_DOMAIN = re.compile(r"[\w-]+(?:\.[\w-]+)+")


# ---- looking at the mail --------------------------------------------------


def ideas_tick(source) -> None:
    """Which topic a few unsorted mails of this mailbox are about."""
    ms = config.get_metadata_store()
    source_id, user_id = str(source.id), source.user_id
    # SCOPE-EXEMPT: the owner's own personal mail.
    rows = ms.fetch_all(
        "SELECT s.signal_id::text AS signal_id, s.title, s.from_addr, s.from_display "
        "FROM signals s WHERE s.user_id = %s AND s.source_id = %s AND s.scope = 'personal' "
        "AND NOT s.sender_hidden AND NOT s.sorted_by_user AND s.own_folder IS NULL "
        "AND s.category = ANY(%s) AND s.label_idea IS NULL "
        "AND COALESCE(s.published_at, s.created_at) > NOW() - %s * INTERVAL '1 day' "
        "AND NOT EXISTS (SELECT 1 FROM email_organize_log l WHERE l.signal_url = s.url "
        "AND l.user_id = s.user_id AND l.op = 'trash' AND l.reversed_at IS NULL) "
        "ORDER BY COALESCE(s.published_at, s.created_at) DESC LIMIT %s",
        (user_id, source_id, list(_UNSORTED), _DAYS, _PER_CHECK),
    )
    if not rows:
        return
    # HARD PRIVACY BOUNDARY: mail only ever goes to an on-box model.
    model = email_classifier.require_local_model(user_id, task="email_classify")
    if model is None:
        return
    deadline = time.monotonic() + _SECONDS

    def ask_all() -> None:
        llm = config.get_llm_provider(model, user_id=user_id)
        for row in rows:
            if time.monotonic() >= deadline:
                return
            key = _topic(llm, row)
            # SCOPE-EXEMPT: the owner's own mail.
            ms.execute(
                "UPDATE signals SET label_idea = %s WHERE signal_id = %s AND user_id = %s",
                (key, row["signal_id"], user_id),
            )

    future = local_llm_task.submit_bounded(ask_all, opportunistic=True)
    if future is not None:
        future.result(timeout=_SECONDS)


def _clean(text: str) -> str:
    text = " ".join((text or "").split())[: email_sorter._LINE_CHARS]
    return neutralize_wrapper_breakout_literals(text, ("email",), case_insensitive=True)


def _topic(llm, row: dict) -> str:
    """The topic's key, or ``''``."""
    # Shorter than the block for sorting: with the address in it 35 of 49 were right, not 45.
    sender = _clean(row["from_display"] or row["from_addr"])
    email = f"<email>\nSender: {sender}\nSubject: {_clean(row['title'])}\n</email>"
    reply = llm.chat(
        messages=[{"role": "user", "content": email}],
        system=_QUESTION,
        max_tokens=email_sorter._MAX_TOKENS,
        temperature=0,
    )
    text = (reply.text or "").strip().lower().lstrip("\"'*`")
    return next(
        (_NAMES[n] for n in sorted(_NAMES, key=len, reverse=True) if text.startswith(n)), ""
    )


# ---- suggestions ----------------------------------------------------------


def _counted(user_id: str) -> list[dict]:
    """The mail of the last 90 days that says something about a missing label."""
    # SCOPE-EXEMPT: the owner's own personal mail.
    return config.get_metadata_store().fetch_all(
        "SELECT s.signal_id::text AS signal_id, lower(s.from_addr) AS from_addr, "
        "s.from_display, s.category, s.label_idea FROM signals s "
        "JOIN sources src ON src.id::text = s.source_id AND src.user_id = s.user_id "
        "AND src.source_type = 'imap' "
        "WHERE s.user_id = %s AND s.scope = 'personal' AND NOT s.sender_hidden "
        "AND NOT s.sorted_by_user AND s.own_folder IS NULL "
        "AND COALESCE(s.published_at, s.created_at) > NOW() - %s * INTERVAL '1 day' "
        "AND NOT EXISTS (SELECT 1 FROM email_organize_log l WHERE l.signal_url = s.url "
        "AND l.user_id = s.user_id AND l.op = 'trash' AND l.reversed_at IS NULL) "
        "ORDER BY COALESCE(s.published_at, s.created_at) DESC",
        (user_id, _DAYS),
    )


def _senders(mails: list[dict]) -> list[str]:
    """Up to three who wrote them, newest first."""
    names = dict.fromkeys((m["from_display"] or m["from_addr"])[:64] for m in mails)
    return list(names)[:3]


def _topic_suggestions(rows: list[dict]) -> list[dict]:
    out = []
    for idea in IDEAS:
        mails = [m for m in rows if m["label_idea"] == idea.key and m["category"] in _UNSORTED]
        if len(mails) >= _TOPIC_MAILS:
            out.append(
                {
                    "key": idea.key,
                    "label": idea.name,
                    "parent": idea.category,
                    "about": idea.about,
                    "match": None,
                    "mails": len(mails),
                    "senders": _senders(mails),
                    "from_label": None,
                }
            )
    return out


def _company_suggestions(user_id: str, rows: list[dict]) -> list[dict]:
    labels = {c["slug"]: c["parent"] for c in email_taxonomy.load_taxonomy(user_id) if c["parent"]}
    totals: dict[str, int] = {}
    places: dict[tuple[str, str], list[dict]] = {}
    for mail in rows:
        totals[mail["category"]] = totals.get(mail["category"], 0) + 1
        domain = email_moves._domain_of(mail["from_addr"]) if "@" in mail["from_addr"] else None
        if domain:
            places.setdefault((domain, mail["category"]), []).append(mail)
    best: dict[str, dict] = {}
    for (domain, slug), mails in places.items():
        count = len(mails)
        full = (
            slug != "other"
            and slug in labels
            and totals[slug] >= _FULL_LABEL
            and count <= _FULL_SHARE * totals[slug]
        )
        if count < _COMPANY_MAILS or not (slug in _UNSORTED or full):
            continue
        if domain in best and best[domain]["mails"] >= count:
            continue
        best[domain] = {
            "key": "from:" + domain,
            "label": (mails[0]["from_display"].strip() or domain)[:64],
            "parent": labels[slug] if full else "admin",
            "about": "",
            "match": {"sender_domain": [domain]},
            "mails": count,
            "senders": _senders(mails),
            "from_label": slug if full else None,
        }
    return list(best.values())


def suggestions(user_id: str) -> list[dict]:
    """At most five, the most mail first. Computed now, nothing stored."""
    rows = _counted(user_id)
    found = _topic_suggestions(rows) + _company_suggestions(user_id, rows)
    if not found:
        return []
    # SCOPE-EXEMPT: per-user settings (no scope column).
    turned_down = {
        r["key"]
        for r in config.get_metadata_store().fetch_all(
            "SELECT key FROM email_label_turned_down WHERE user_id = %s", (user_id,)
        )
    }
    names = {c["label"].lower() for c in email_taxonomy.load_taxonomy(user_id)}
    rules = [r["match"] for r in email_taxonomy.list_rules(user_id) if r["enabled"]]
    domains = [str(d).lower() for m in rules for d in m.get("sender_domain") or []]
    addressed = {
        email_moves._domain_of(str(a).lower()) for m in rules for a in m.get("sender") or []
    }

    def ruled(key: str) -> bool:
        company = key.removeprefix("from:")
        return key.startswith("from:") and (
            company in addressed or any(company == d or company.endswith("." + d) for d in domains)
        )

    found = [
        s
        for s in found
        if s["key"] not in turned_down and not ruled(s["key"]) and s["label"].lower() not in names
    ]
    found.sort(key=lambda s: (-s["mails"], s["key"]))
    return found[:_MAX_SUGGESTIONS]


def _company(key: str) -> str | None:
    """The domain of a ``from:`` key, or None for a topic key; 422 for anything else."""
    if key in _BY_KEY:
        return None
    domain = key.removeprefix("from:").lower()
    if key.startswith("from:") and len(domain) <= 128 and _DOMAIN.fullmatch(domain):
        return domain
    raise HTTPException(status_code=422, detail={"code": "unknown_key"})


def mail_of(user_id: str, key: str) -> tuple[dict | None, list[str] | None]:
    """The mail of a suggestion, as a rule's match or as signal ids."""
    domain = _company(key)
    if domain:
        return {"sender_domain": [domain]}, None
    return None, [
        r["signal_id"]
        for r in _counted(user_id)
        if r["label_idea"] == key and r["category"] in _UNSORTED
    ]


def turn_down(user_id: str, key: str) -> None:
    """Remembered for good."""
    domain = _company(key)
    # SCOPE-EXEMPT: per-user settings (no scope column).
    config.get_metadata_store().execute(
        "INSERT INTO email_label_turned_down (user_id, key) VALUES (%s, %s) "
        "ON CONFLICT (user_id, key) DO NOTHING",
        (user_id, "from:" + domain if domain else key),
    )
