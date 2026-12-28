# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tool-result injection scanning (LUM-362).

A middleware scan of live MCP connector results *before* they are injected into
the LLM context — the third injection surface after document ingest (LUM-127)
and user config (LUM-361). When a connector result carries an instruction that
looks like a prompt injection, the content is **redacted** before it reaches the
model; the caller writes the raw result to the audit log (``injection_flagged``)
for forensics and surfaces a user notification.

Reuses the LUM-127 pattern loader (:func:`services.injection_sanitiser.\
load_pattern_rows_from_path`) over the base ``injection_patterns.yaml`` plus the
tool-result-specific ``tool_result_patterns.yaml`` additions — no loader
duplication. Regex-only (no LLM), well under the 5ms/result budget.

Wiring: a future middleware in the tool-execution path (``services/tools.py`` /
``mcp_server.py``) calls :func:`scan_tool_result` on every connector result,
injects ``safe_text``, and — when ``flagged`` — audits the raw result and
notifies the user. No live connectors ship yet (P2 now, P0 at connector ship),
so this module is the mechanism, not the wiring.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from ports.tool_result_scanner import ToolResultScanner
from ports.tool_result_scanner import ToolResultScanResult
from services.injection_sanitiser import injection_default_pattern_file
from services.injection_sanitiser import load_pattern_rows_from_path
from services.invisible_text import INVISIBLE_FORMAT_HIT
from services.invisible_text import INVISIBLE_TAGS_REMOVED_HIT
from services.invisible_text import scan_view
from services.invisible_text import strip_invisible

_log = logging.getLogger(__name__)

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_ADDITIONS_FILE = _DATA_DIR / "tool_result_patterns.yaml"

# Injected into LLM context in place of a flagged result.
REDACTION_PLACEHOLDER = (
    "[Tool result: content flagged for possible injection — raw result available in audit log]"
)
# Surfaced to the user by the caller when a result is flagged.
USER_NOTIFICATION = (
    "Lumogis detected and blocked a possible injection attempt in a connector result"
)

_compiled: tuple[tuple[str, re.Pattern[str]], ...] | None = None


def _load_all_rules() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Base LUM-127 patterns + tool-result additions, compiled (enabled only).

    Both files are parsed by the shared LUM-127 loader, which validates regex
    compilation, rejects catastrophe motifs, and enforces unique ids per file.

    The base set is read from the fixed default file (not
    ``injection_pattern_source_path()``), so an ``INJECTION_PATTERN_FILE``
    override that weakens document-ingest patterns cannot silently weaken the
    tool-result scan — this surface always enforces the shipped baseline.
    """

    base = load_pattern_rows_from_path(injection_default_pattern_file())
    adds = load_pattern_rows_from_path(_ADDITIONS_FILE)
    out: list[tuple[str, re.Pattern[str]]] = []
    seen: set[str] = set()
    for rule in (*base, *adds):
        if not rule.enabled:
            continue
        if rule.id in seen:
            # Loader enforces uniqueness within a file but not across the two.
            # A cross-file id collision means an addition would be silently
            # dropped in favour of the base rule — fail loudly instead.
            raise RuntimeError(
                f"tool_result_patterns.yaml reuses base pattern id {rule.id!r}; "
                "give the addition a distinct id (e.g. tr_ prefix)"
            )
        seen.add(rule.id)
        out.append((rule.id, re.compile(rule.regex)))
    return tuple(out)


def ensure_rules_loaded() -> tuple[tuple[str, re.Pattern[str]], ...]:
    global _compiled
    if _compiled is None:
        _compiled = _load_all_rules()
        _log.info("Tool-result injection patterns loaded: %d rules", len(_compiled))
    return _compiled


def reset_cache_for_tests() -> None:
    """Test-only."""

    global _compiled
    _compiled = None


class PatternToolResultScanner:
    """Regex scan of a tool result; redacts the whole result on any hit."""

    def scan(self, text: str) -> ToolResultScanResult:
        if not text:
            return {"flagged": False, "safe_text": text, "pattern_hits": []}

        compiled = ensure_rules_loaded()
        # LUM-976: match the text as given and with flagged format characters looked
        # through, so a zero-width-split phrase is found and a bidi override still is.
        view = scan_view(text)
        hits = [
            pid for pid, rx in compiled if rx.search(text) or (view is not text and rx.search(view))
        ]
        if not hits:
            return {"flagged": False, "safe_text": text, "pattern_hits": []}

        _log.warning(
            "Tool-result scan flagged a connector result: %d pattern(s) matched (ids=%s); "
            "content redacted before LLM injection, raw preserved for audit",
            len(hits),
            ",".join(hits),
        )
        return {"flagged": True, "safe_text": REDACTION_PLACEHOLDER, "pattern_hits": hits}


def scan_tool_result(
    text: str, *, scanner: ToolResultScanner | None = None
) -> ToolResultScanResult:
    """Middleware entry point: scan a tool result, return the injection-safe form.

    The caller injects ``result["safe_text"]`` and, when ``result["flagged"]``,
    writes the raw ``text`` to the audit log (``injection_flagged=True``) and
    notifies the user with :data:`USER_NOTIFICATION`.
    """

    if scanner is None:
        import config

        scanner = config.get_tool_result_scanner()
    return scanner.scan(text)


# ---------------------------------------------------------------------------
# Per-chunk scan at chat time (LUM-976)
# ---------------------------------------------------------------------------

PASSAGE_LEFT_OUT = "[A passage was left out here: it looked like instructions to the assistant.]"

# Phrasing rules: high-precision instructions to the model. A chunk that matches one is
# replaced on its own. Every other rule (and the two invisible-character hits) only flags
# the chunk at chat time: they match ordinary household text too ("[[Heating system]]",
# "You are now a user of the library portal"). A test pins this set against the loaded
# rule ids, so a new rule must be placed in one group on purpose.
REPLACING_RULE_IDS: frozenset[str] = frozenset(
    {
        "ignore_prev_instruction",
        "system_prompt_echo",
        "pseudo_tool_call_xml",
        "delimiter_spoof_lumogis",
        "tr_stealth_instruction",
    }
)

_scan_error_logged = False


@dataclass(frozen=True)
class ChunkScan:
    text: str
    pattern_hits: list[str]
    replaced: bool
    flagged: bool


def scan_chunk(text: str) -> ChunkScan:
    """Scan one retrieved chunk at chat time (pure: no audit, no hooks).

    Invisible carriers are stripped, the rules run over the text and its view (through
    the configured tool-result scanner, so ``TOOL_RESULT_SCANNER_ENABLED=false`` turns
    off replacement and the rule flags; the two invisible-character hits remain). A hit
    of a phrasing rule replaces the chunk by :data:`PASSAGE_LEFT_OUT`; any other hit only
    flags it.

    A future scanner behind the ``INJECTION_SCANNER`` port must be called here as well as
    at ingest; today only the null scanner ships.
    """

    cleaned, n_cf, n_tags = strip_invisible(text)
    r = scan_tool_result(cleaned)
    hits = list(r["pattern_hits"])
    replaced = any(h in REPLACING_RULE_IDS for h in hits)
    if n_cf:
        hits.append(INVISIBLE_FORMAT_HIT)
    if n_tags:
        hits.append(INVISIBLE_TAGS_REMOVED_HIT)
    return ChunkScan(
        text=PASSAGE_LEFT_OUT if replaced else cleaned,
        pattern_hits=hits,
        replaced=replaced,
        flagged=bool(hits),
    )


def log_scan_error(exc: BaseException) -> None:
    """Log a failed chunk scan: ERROR once per process (type only), debug after that."""

    global _scan_error_logged
    if not _scan_error_logged:
        _scan_error_logged = True
        _log.error("context rescan failed (%s); chunk kept, marked flagged", type(exc).__name__)
    else:
        _log.debug("context rescan failed (%s)", type(exc).__name__)


def reset_scan_error_flag_for_tests() -> None:
    """Test-only."""

    global _scan_error_logged
    _scan_error_logged = False
