# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Middleware guard for live MCP / LLM tool results (LUM-362).

Applied from :func:`services.tools.run_tool` so every connector result is
scanned before it re-enters the LLM context. Flagged results are redacted for
the model; the raw payload is preserved in ``audit_log`` for forensics.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from datetime import timezone
from typing import Any

import hooks
from actions.audit import write_audit
from events import Event
from models.actions import AuditEntry
from services.invisible_text import INVISIBLE_TAGS_REMOVED_HIT
from services.invisible_text import strip_invisible
from services.tool_result_scanner import REDACTION_PLACEHOLDER
from services.tool_result_scanner import REPLACING_RULE_IDS
from services.tool_result_scanner import USER_NOTIFICATION
from services.tool_result_scanner import scan_tool_result

import config

_log = logging.getLogger(__name__)

_TOOL_RESULT_FLAGGED_ACTION = "__injection__.tool_result_flagged"
# Keep audit rows bounded while preserving enough context for review.
_RAW_AUDIT_MAX_CHARS = 16_000
# LUM-976: JSON results are walked (leaves and keys) and scanned in decoded form up to
# this size and depth; beyond them the text path applies.
GUARD_JSON_MAX_CHARS = 1_000_000
_JSON_DEPTH_MAX = 32


class _DepthCapped(Exception):
    """The JSON is nested deeper than the walk goes: the text path applies instead."""


def _strip_json(obj: Any, depth: int = 0) -> tuple[Any, int, bool]:
    """Strip invisible carriers from every string leaf and dict key of *obj*.

    Returns ``(cleaned, tags_removed, changed)``. Raises :class:`_DepthCapped` when a
    container sits deeper than the depth cap, so its strings are never left unvisited.
    """

    if isinstance(obj, str):
        res = strip_invisible(obj)
        return res.text, res.tags_removed, res.text is not obj
    if depth >= _JSON_DEPTH_MAX:
        raise _DepthCapped
    tags = 0
    changed = False
    if isinstance(obj, dict):
        out_d: dict[Any, Any] = {}
        for k, v in obj.items():
            ck, tk, chk = _strip_json(k, depth + 1)
            cv, tv, chv = _strip_json(v, depth + 1)
            tags += tk + tv
            changed = changed or chk or chv
            out_d[ck] = cv
        return out_d, tags, changed
    if isinstance(obj, list):
        out_l = []
        for v in obj:
            cv, tv, chv = _strip_json(v, depth + 1)
            tags += tv
            changed = changed or chv
            out_l.append(cv)
        return out_l, tags, changed
    return obj, 0, False


def _audit_and_notify(
    raw: str,
    *,
    user_id: str,
    tool_name: str,
    pattern_hits: list[str],
    audit_text: bool,
    action: str,
) -> None:
    iso_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # The audit row keeps the original text, invisible characters included, so a
    # smuggled payload stays visible for forensics.
    write_audit(
        AuditEntry(
            user_id=user_id,
            action_name=_TOOL_RESULT_FLAGGED_ACTION,
            connector="orchestrator",
            mode="scan",
            input_summary=json.dumps(
                {
                    "tool": tool_name,
                    "pattern_hits": pattern_hits,
                    "injection_flagged": True,
                }
            ),
            result_summary=raw[:_RAW_AUDIT_MAX_CHARS] if audit_text else "",
            executed_at=datetime.now(timezone.utc),
        )
    )

    hooks.fire_background(
        Event.INJECTION_FLAGGED,
        user_id=user_id,
        source=f"tool:{tool_name}",
        file_path=f"<tool_result:{tool_name}>",
        chunk_index=None,
        severity="high" if action == "redact" else "low",
        action=action,
        pattern_hits=pattern_hits,
        sanitised_at=iso_now,
        stage="tool_result_middleware",
    )

    _log.warning(
        "tool_result_injection_flagged user_id=%s tool=%s patterns=%s action=%s — %s",
        user_id,
        tool_name,
        ",".join(pattern_hits),
        action,
        USER_NOTIFICATION,
    )


def guard_tool_result(
    raw: str,
    *,
    user_id: str,
    tool_name: str,
    audit_text: bool = True,
    prescanned: bool = False,
) -> str:
    """Scan *raw* tool output; return injection-safe text for the LLM loop.

    ``audit_text=False`` keeps the raw text out of the flagged audit row (web search: the
    text holds URLs and the member's query words); the row keeps pattern ids only.

    ``prescanned=True`` means every chunk text in *raw* already went through
    :func:`services.tool_result_scanner.scan_chunk` (``search_files`` with the context
    re-scan on); such a result is redacted only when a phrasing rule hit, so one flagged
    passage does not blank the whole result (LUM-976).

    Invisible carriers (tag block, variation-selector runs) are stripped first; for a JSON
    result the leaves and keys are stripped and the decoded form is scanned too, because
    in-process tools write JSON with ``ensure_ascii`` and the escapes hide zero-width and
    bidi characters from the regexes. A hit seen only in the decoded form redacts on a
    phrasing rule and is logged otherwise.
    """

    if not raw or not config.is_tool_result_scanner_enabled():
        return raw

    returned = raw
    n_tags = 0
    decoded_text: str | None = None
    obj: Any = None
    if len(raw) <= GUARD_JSON_MAX_CHARS and raw.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, (dict, list)):
                obj = parsed
        except (ValueError, RecursionError):
            obj = None
    if obj is not None:
        try:
            cleaned_obj, n_tags, changed = _strip_json(obj)
            if changed:
                returned = json.dumps(cleaned_obj)
            decoded_text = json.dumps(cleaned_obj, ensure_ascii=False)
        except Exception:  # includes _DepthCapped: the text path strips the raw text
            _log.debug("guard json walk failed; text path", exc_info=True)
            obj = None
            decoded_text = None
            returned = raw
            n_tags = 0
    if obj is None:
        returned, _n_cf, n_tags = strip_invisible(raw)

    text_hits = list(scan_tool_result(returned).get("pattern_hits") or [])
    decoded_hits: list[str] = []
    if decoded_text is not None:
        decoded_hits = [
            h
            for h in (scan_tool_result(decoded_text).get("pattern_hits") or [])
            if h not in text_hits
        ]
    all_hits = [*text_hits, *decoded_hits]
    if n_tags:
        all_hits.append(INVISIBLE_TAGS_REMOVED_HIT)

    phrasing_hit = any(h in REPLACING_RULE_IDS for h in all_hits)
    redact = phrasing_hit or (not prescanned and bool(text_hits))

    if redact:
        _audit_and_notify(
            raw,
            user_id=user_id,
            tool_name=tool_name,
            pattern_hits=all_hits,
            audit_text=audit_text,
            action="redact",
        )
        return REDACTION_PLACEHOLDER

    if n_tags:
        _audit_and_notify(
            raw,
            user_id=user_id,
            tool_name=tool_name,
            pattern_hits=all_hits,
            audit_text=audit_text,
            action="strip",
        )
        return returned

    if all_hits:
        _log.info("tool result: flagged, kept (tool=%s, rules=%s)", tool_name, ",".join(all_hits))
    return returned
