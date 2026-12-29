# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Web search in chat (LUM-56).

On a turn the member sent with *Search the web* on, Core — not the model — writes a short
search query on this computer from the member's own words, asks a self-hosted SearXNG,
and returns the results as **untrusted** fragments for the context block. Nothing here
raises: every failure becomes a step that says what did not happen.

What leaves the box is only the query an on-box model wrote, after the deterministic
:func:`query_looks_private` filter. The query is never logged at INFO or above and never
written to the audit log.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timezone
from typing import Literal
from urllib.parse import urlparse

from actions.audit import write_audit
from models.actions import AuditEntry
from models.privacy_mode import OutboundUse
from ports.web_search import WebSearchError
from rate_limit import RequestRateLimiter
from services.injection_sanitiser import ResolvedOrigin
from services.injection_sanitiser import sanitize_attribute_source_token
from services.routing import DataClass
from services.tool_result_guard import guard_tool_result

import config
from services import local_llm_task
from services import privacy_mode
from services import task_models

_log = logging.getLogger(__name__)

ROUTER_LABEL = DataClass.web
QUERY_DEADLINE_S = 10.0
QUERY_MAX_WORDS = 12
QUERY_MAX_CHARS = 120
QUERY_INPUT_MAX_CHARS = 2000
FRAGMENT_MAX_TOKENS = 600
FRAGMENT_SHARE = 0.08

# Tuned on llama3.2:3b (LUM-1093, 2026-12-18). The first wording made the model answer the
# question ("Boil for 6-7 minutes for large eggs.") in about half of 20 household questions,
# so it now says plainly never to answer. Few-shot examples were tried and dropped: on a
# short follow-up ("and in Paris?") the model copied the examples' words into the query.
QUERY_SYSTEM_PROMPT = (
    "You turn the user's message into a web search query. You never answer the message "
    "and never add facts or words of your own. Reply with one line only: the search "
    "query, at most 12 words, in the same language as the user's message, made of the "
    "key words from the message that a search engine needs. If the message is short, "
    "repeat its own words. Never include names of people, e-mail addresses, phone "
    "numbers, account, card or ID numbers, street addresses or passwords from the "
    "message, unless the message is a lookup of that exact public thing. No quotes and "
    "no explanation."
)

# Every step label web search can produce (a test pins the set; each ≤ 80 characters).
LABEL_SEARCHED = "Searched the web"
LABEL_NOTHING = "Searched the web: nothing found"
LABEL_NOT_USED = "Searched the web: results not used"
LABEL_OFF = "Web search is off"
LABEL_PRIVACY = "Web search is off at your privacy level"
LABEL_RATE = "Too many web searches; try again in a minute"
LABEL_BUSY = "Could not search the web: this computer was busy"
LABEL_NO_MODEL = "Could not search the web: no model here to write the search words"
LABEL_NO_ANSWER = "Could not search the web: web search did not answer"
LABEL_ENGINES = "Search engines did not answer"
LABEL_PRIVATE = "Did not search: the search words looked private"
STEP_LABELS = frozenset(
    {
        LABEL_SEARCHED,
        LABEL_NOTHING,
        LABEL_NOT_USED,
        LABEL_OFF,
        LABEL_PRIVACY,
        LABEL_RATE,
        LABEL_BUSY,
        LABEL_NO_MODEL,
        LABEL_NO_ANSWER,
        LABEL_ENGINES,
        LABEL_PRIVATE,
    }
)

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGIT_SEP = re.compile(r"(?<=\d)[ .\-](?=\d)")
_LONG_DIGITS = re.compile(r"\d{6,}")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")
_URL_USERINFO = re.compile(r"://[^/\s]*@")


@dataclass
class WebSearchOutcome:
    """What one searched turn produced. ``fragments``, ``origins`` and ``sources`` are
    parallel (one per hit, in result order)."""

    step: dict
    fragments: list[str] = field(default_factory=list)
    origins: list[ResolvedOrigin] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    hit_count: int = 0


# ── availability ────────────────────────────────────────────────────────────


def _lookup_allowed(user_id: str | None) -> bool:
    """May this member (``None`` = the household) make online lookups? Fails closed.

    The only caller of LUM-1092's ``privacy_mode.allows`` in web search.
    """
    try:
        return privacy_mode.allows(user_id, OutboundUse.ONLINE_LOOKUP)
    except Exception as exc:  # noqa: BLE001 - a second fail-closed layer
        _log.warning("web_search: privacy check failed (%s)", type(exc).__name__)
        return False


def availability(user_id: str | None) -> Literal["on", "off", "privacy_level"]:
    """``off`` without a backend, after the admin's Turn off or when that switch can't be
    read; ``privacy_level`` when the member's level does not allow lookups; else ``on``.
    Never raises."""
    try:
        if config.get_web_search_provider() is None:
            return "off"
        from services import compose_toggle
        from services import web_search_toggle

        if compose_toggle.switched_off(web_search_toggle.SPEC):
            return "off"
        return "on" if _lookup_allowed(user_id) else "privacy_level"
    except Exception as exc:  # noqa: BLE001
        _log.warning("web_search: availability check failed (%s)", type(exc).__name__)
        return "off"


# ── the query ───────────────────────────────────────────────────────────────


def query_looks_private(q: str) -> bool:
    """The minimum that makes "only a short query leaves" hold (not a sensitivity check).

    True for an e-mail address, a run of 6+ digits once separators between digits are
    removed (phone, account, card numbers), an IBAN-shaped token, or a URL with user info.
    Names, street addresses, postcodes, plates and ``/`` dates pass on purpose.
    """
    if _EMAIL.search(q) or _URL_USERINFO.search(q) or _IBAN.search(q):
        return True
    return bool(_LONG_DIGITS.search(_DIGIT_SEP.sub("", q)))


def _clean_query(raw: str) -> str | None:
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"^query\s*:\s*", "", line, flags=re.IGNORECASE)
        line = line.strip(" \t\"'`“”‘’")
        words = line.split()[:QUERY_MAX_WORDS]
        out = " ".join(words)[:QUERY_MAX_CHARS].strip()
        return out or None
    return None


def _writer_model(user_id: str, turn_model: str | None) -> str | None:
    """The model on this computer that writes the search words, or ``None``."""
    if turn_model:
        try:
            if task_models.is_on_box_local(turn_model):
                return turn_model
        except Exception:  # noqa: BLE001 - an unknown alias falls to the task model
            pass
    task_model = task_models.resolve_task_model("web_query", user_id=user_id)
    return privacy_mode.resolve_job_model(task_model, user_id)


def write_query(
    typed: str, *, user_id: str, turn_model: str | None = None, writer: str | None = None
) -> str | None:
    """A short search query written on this computer from the message sent this time.

    The only input is that message (never history, answers, documents or memory). ``None``
    when no on-box model is available, the writer is busy or late, or it wrote nothing.
    Never raises. ``writer`` is the model when the caller has resolved it already.
    """
    outcome = "no_model"
    try:
        model = writer or _writer_model(user_id, turn_model)
        if model is None:
            _log.info("web_search query_failed outcome=%s", outcome)
            return None
        outcome = "empty"
        raw = local_llm_task.run_bounded_completion(
            model,
            system=QUERY_SYSTEM_PROMPT,
            prompt=typed[-QUERY_INPUT_MAX_CHARS:],
            user_id=user_id,
            max_tokens=64,
            deadline_seconds=QUERY_DEADLINE_S,
        )
        query = _clean_query(raw or "")
        if query is None:
            _log.info("web_search query_failed outcome=%s", outcome)
            return None
        _log.debug("web_search query written chars=%d", len(query))
        return query
    except Exception as exc:  # noqa: BLE001 - never raises
        _log.info("web_search query_failed outcome=error:%s", type(exc).__name__)
        return None


# ── rate limit and audit ────────────────────────────────────────────────────

_limiter: RequestRateLimiter | None = None
_limiter_lock = threading.Lock()


def _rate_limiter() -> RequestRateLimiter:
    global _limiter
    with _limiter_lock:
        if _limiter is None:
            _limiter = RequestRateLimiter(
                max_requests=config.get_web_search_per_member_per_minute(), window_seconds=60
            )
        return _limiter


def _reset_for_tests() -> None:
    global _limiter
    _limiter = None


def audit(user_id: str, *, hits: int, degraded: bool) -> None:
    """One audit row: the result count and the degraded flag. Never the query or URLs."""
    try:
        write_audit(
            AuditEntry(
                user_id=user_id,
                action_name="web_search.searched",
                connector="web_search",
                mode="read",
                input_summary=json.dumps({"results": hits, "degraded": degraded}),
                result_summary="",
                executed_at=datetime.now(timezone.utc),
            )
        )
    except Exception:  # noqa: BLE001
        _log.warning("web_search: audit write failed")


# ── the turn ────────────────────────────────────────────────────────────────


def _not_run(label: str, query: str | None = None) -> WebSearchOutcome:
    step: dict = {"kind": "web", "label": label, "ran": False}
    if query:
        step["query"] = query
    return WebSearchOutcome(step=step)


def web_origin(host: str) -> ResolvedOrigin:
    """The origin of a piece of web text (a search result, or a page saved in a note)."""
    return {
        "trusted": False,
        "scope": "unknown",
        "source": sanitize_attribute_source_token(f"web:{host}"),
        "session_id": None,
        "ingested": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pattern_hits": [],
    }


def run(question: str, *, user_id: str, turn_model: str | None = None) -> WebSearchOutcome:
    """The whole sequence for one turn. ``question`` is the message sent now. Never raises."""
    try:
        return _run(question, user_id=user_id, turn_model=turn_model)
    except Exception as exc:  # noqa: BLE001
        _log.warning("web_search: unexpected failure (%s)", type(exc).__name__)
        return _not_run(LABEL_NO_ANSWER)


def _unavailable(user_id: str) -> WebSearchOutcome | None:
    """The refusal when web search is off or the member's level does not allow it, else None."""
    avail = availability(user_id)
    if avail == "off":
        _log.debug("web_search skipped reason=off")
        return _not_run(LABEL_OFF)
    if avail == "privacy_level":
        _log.debug("web_search skipped reason=privacy_level")
        return _not_run(LABEL_PRIVACY)
    return None


def _run(question: str, *, user_id: str, turn_model: str | None) -> WebSearchOutcome:
    refused = _unavailable(user_id)
    if refused is not None:
        return refused
    provider = config.get_web_search_provider()
    if provider is None:
        return _not_run(LABEL_OFF)
    if not provider.healthy():
        _log.info("web_search provider_unhealthy")
        return _not_run(LABEL_NO_ANSWER)
    writer = _writer_model(user_id, turn_model)  # ``run`` catches a failed lookup
    if writer is None:
        _log.info("web_search query_failed outcome=no_model")
        return _not_run(LABEL_NO_MODEL)
    query = write_query(question, user_id=user_id, writer=writer)
    if query is None:
        return _not_run(LABEL_BUSY)
    if query_looks_private(query):
        _log.info("web_search query_refused")
        return _not_run(LABEL_PRIVATE)
    if not _rate_limiter().check(user_id):
        _log.info("web_search rate_limited")
        return _not_run(LABEL_RATE)
    # Asked again: writing the words takes a while, and the level or the switch may have
    # changed since.
    refused = _unavailable(user_id)
    if refused is not None:
        return refused
    try:
        result = provider.search(query, max_results=config.get_web_search_max_results())
    except WebSearchError as exc:
        _log.warning("web_search provider_failed code=%s", exc.code)
        return _not_run(LABEL_NO_ANSWER, query)
    if result.degraded:
        _log.info("web_search degraded engines=%s", ",".join(result.unresponsive_engines))
    audit(user_id, hits=len(result.hits), degraded=result.degraded)
    if not result.hits:
        if result.degraded:
            return _not_run(LABEL_ENGINES, query)
        return WebSearchOutcome(
            step={"kind": "web", "label": LABEL_NOTHING, "query": query, "count": 0, "ran": True}
        )
    outcome = WebSearchOutcome(
        step={"kind": "web", "label": LABEL_SEARCHED, "query": query, "count": 0, "ran": True}
    )
    for hit in result.hits:
        host = (urlparse(hit.url).hostname or "unknown").lower()[:253]
        text = guard_tool_result(
            f"{hit.title}\n{hit.snippet}\n({hit.url})",
            user_id=user_id,
            tool_name="web_search",
            audit_text=False,
        )
        outcome.fragments.append(text)
        outcome.origins.append(web_origin(host))
        outcome.sources.append({"url": hit.url, "title": hit.title, "host": host})
    outcome.hit_count = len(outcome.fragments)
    outcome.step["count"] = outcome.hit_count
    return outcome
