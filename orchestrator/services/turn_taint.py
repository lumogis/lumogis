# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Write-action taint check for chat tool calls (LUM-976, ADR 039 follow-on).

Pure: no DB, no hooks, no config reads. Decides whether one **sensitive** chat tool call
(a write, a tool that reaches outside the household, or a capability tool that declares
external endpoints) must be escalated to Ask, from what the turn holds.

The chat routes record which text the member wrote and which text came from outside
(documents, attachments, web results, session memory, graph, earlier answers, tool
results). Two rules, in order:

1. **Argument rule** (a *copy detector*): a value in the call's arguments that appears in
   outside text and not in the member's own text. It names the more specific reason
   (``untrusted_argument``). It does **not** catch a value the model *derived* (an address
   looked up from a name, a rephrased path, an equivalent URL form, a homograph).
2. **Context rule**: any outside text in the turn forces the call (``untrusted_context``).
   This is the floor. Relaxing it needs an approval card or typed provenance, not rule 1.

``None`` provenance, a decision error and a lookup error all fail closed.

Known limits of "member text" (see the ADR): text the member pastes into the question is
member text; on the legacy ``/v1`` route a client may inline attached file text into a
``user`` message; roles come from the client's ``messages``; a capability's tool
descriptions are third-party text that is not in the corpus.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any
from typing import Iterable
from typing import Literal
from typing import Mapping
from urllib.parse import urlsplit

from services.invisible_text import scan_view
from services.invisible_text import strip_invisible

_log = logging.getLogger(__name__)

ArgPolicy = Literal["sensitive", "closed_set"]

# A raw outside piece is cut before normalising (NFKC can expand a character, U+FDFA to
# 18), and the stored outside corpus stops growing at the corpus cap. A piece beyond
# either cap still sets ``has_outside``, so a cap never weakens a decision.
OUTSIDE_PIECE_MAX = 200_000
OUTSIDE_CORPUS_MAX = 1_000_000

_MAX_LEAVES = 64
_MAX_DEPTH = 6
_MIN_VALUE_LEN = 3
# The detectors backtrack badly on long runs without separators; a leaf is cut here before
# they run. Rule 2 (any outside text forces the call) is the floor for what is not inspected.
_LEAF_MAX = 2_000
_SEP = "\x00"  # never produced by normalise(), so no match spans two pieces

NEEDS_APPROVAL_DETAIL = (
    "This action needs the member's approval, and Lumogis cannot ask for it here yet. "
    "It was not run. Tell the member it needs their approval. "
    "Do not call it again in this answer."
)


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")
_DIGIT_SEP_RE = re.compile(r"(?<=\d)[\s.,'’\-](?=\d)")


def normalise(text: str) -> str:
    """The comparison form of *text*: invisible characters gone, NFKC, casefold, one space
    between words, and no separators between digits ("+61 412 345 678" -> "+61412345678")."""

    s = scan_view(strip_invisible(text).text).replace(_SEP, " ")
    s = unicodedata.normalize("NFKC", s).casefold()
    s = _WS_RE.sub(" ", s).strip()
    return _DIGIT_SEP_RE.sub("", s)


# ---------------------------------------------------------------------------
# Tool metadata and decision
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolSafety:
    """What the check needs to know about one tool (Core-known facts only)."""

    name: str
    connector: str
    action_type: str
    is_write: bool
    # A capability route declares ``external_endpoints``, or an in-process ``ToolSpec``
    # declares ``egress=True``.
    egress: bool = False
    arg_policy: Mapping[str, ArgPolicy] | None = None

    @property
    def sensitive(self) -> bool:
        return self.is_write or self.egress


@dataclass(frozen=True)
class TaintDecision:
    force_ask: bool
    reason: (
        Literal["no_provenance", "untrusted_argument", "untrusted_context", "decision_error"] | None
    )
    # Sorted unique kinds of the sensitive values found. Kinds only, never values.
    arg_kinds: tuple[str, ...] = ()


@dataclass(frozen=True)
class SensitiveValue:
    kind: Literal["email", "url", "host", "path", "phone", "number", "declared"]
    forms: tuple[str, ...]


class TurnProvenance:
    """Which text of one chat turn the member wrote and which came from outside.

    One per request; the same object lives on ``SessionParams``. It is mutated
    (:meth:`add_outside`) while it sits on a frozen ``SessionParams``. That is safe
    because one request builds it and only that request's loop, one generator never
    consumed by two threads, touches it.

    Each corpus is a list of normalised pieces, each normalised once. The pieces are
    joined with ``"\\x00"`` and the joined string is cached; :meth:`add_outside` only
    queues the new piece and drops the outside join.
    """

    def __init__(self, *, member_texts: Iterable[str], outside_texts: Iterable[str] = ()):
        self._member_raw: list[str] = [t for t in member_texts if isinstance(t, str) and t.strip()]
        self._member_join: str | None = None
        self._outside_pending: list[str] = []
        self._outside_pieces: list[str] = []
        self._outside_len = 0
        self._outside_join: str | None = None
        self._has_outside = False
        for t in outside_texts:
            self.add_outside(t)
        self._read_this_turn = False  # what came before the turn doesn't count

    @classmethod
    def for_chat(
        cls,
        *,
        question: str,
        history: Iterable[Any] = (),
        member_blocks: Iterable[str] = (),
        outside_blocks: Iterable[str] = (),
        outside_texts: Iterable[str] = (),
    ) -> TurnProvenance:
        """Provenance of one chat turn.

        Member text: the question, every history message whose role is ``user`` except a
        continued-chat summary seed, and each non-empty member block (the member's own
        instructions; the project's only when the member owns it). Outside text: every
        other history message whatever its role, the summary seed (model-written text with
        the member's role), each ``outside_blocks`` entry (another member's project
        instructions), and ``outside_texts`` (the looked-up fragments).

        Known limit: roles come from the client's ``messages``, so a household-shared chat
        continued in a new chat seeds the other member's questions as ``user`` messages.
        Rule 2 still forces every sensitive call there. Before rule 2 is relaxed, member
        text must come from saved messages authored by this member, and the summary-seed
        prefix rule below should be deleted rather than kept beside it.
        """

        from services.conversations import CONTINUE_SUMMARY_PREFIX

        member: list[str] = [question if isinstance(question, str) else str(question)]
        outside: list[str] = []
        for m in history or ():
            if isinstance(m, Mapping):
                role, content = m.get("role"), m.get("content")
            else:
                role, content = getattr(m, "role", None), getattr(m, "content", None)
            text = content if isinstance(content, str) else str(content or "")
            if role == "user" and not text.startswith(CONTINUE_SUMMARY_PREFIX):
                member.append(text)
            else:
                outside.append(text)
        member.extend(b for b in member_blocks if b)
        outside.extend(b for b in outside_blocks if b)
        outside.extend(outside_texts)
        return cls(member_texts=member, outside_texts=outside)

    @classmethod
    def for_speaker(
        cls, *, utterance: str, history: Iterable[tuple[str, str, bool]] = ()
    ) -> TurnProvenance:
        """Provenance of one Home Assistant speaker turn (LUM-907).

        ``history`` is Lumogis's own saved copy of this voice conversation, never anything the
        component sends: ``(role, content, clean)``. Member text is this utterance and the
        earlier ``member`` messages. Outside text is an earlier Lumogis answer whose ``clean``
        flag is false (that turn read a document or the house). A clean answer is in neither
        corpus: it is Core's own words about the member's own request.
        """
        member = [utterance if isinstance(utterance, str) else str(utterance)]
        outside: list[str] = []
        for role, content, clean in history or ():
            if role == "member":
                member.append(content)
            elif not clean:
                outside.append(content)
        return cls(member_texts=member, outside_texts=outside)

    def add_outside(self, text: str) -> None:
        """Record outside text (a tool result). Blank text is ignored."""

        if not isinstance(text, str) or not text.strip():
            return
        self._has_outside = self._read_this_turn = True
        self._outside_pending.append(text[:OUTSIDE_PIECE_MAX])

    @property
    def has_outside(self) -> bool:
        return self._has_outside

    @property
    def read_this_turn(self) -> bool:
        """Whether this turn itself brought in outside text, unlike ``has_outside`` (history)."""
        return self._read_this_turn

    def contains_member(self, value_norm: str) -> bool:
        if self._member_join is None:
            self._member_join = _SEP.join(normalise(t) for t in self._member_raw)
        return value_norm in self._member_join

    def contains_outside(self, value_norm: str) -> bool:
        if self._outside_pending:
            self._absorb_pending()
        if self._outside_join is None:
            self._outside_join = _SEP.join(self._outside_pieces)
        return value_norm in self._outside_join

    def _absorb_pending(self) -> None:
        pending, self._outside_pending = self._outside_pending, []
        try:
            for raw in pending:
                for form in _piece_forms(raw):
                    if self._outside_len >= OUTSIDE_CORPUS_MAX:
                        return
                    norm = normalise(form)
                    norm = norm[: OUTSIDE_CORPUS_MAX - self._outside_len]
                    if norm:
                        self._outside_pieces.append(norm)
                        self._outside_len += len(norm)
        finally:
            self._outside_join = None


def _piece_forms(raw: str) -> list[str]:
    """The text, plus (when it parses as JSON) its non-escaped form, best effort.

    ``search_files`` and other in-process tools write ``json.dumps`` with ``ensure_ascii``,
    which would hide a non-ASCII host or an accented value from the corpus.
    """

    forms = [raw]
    if raw.lstrip()[:1] in ("{", "["):
        try:
            forms.append(json.dumps(json.loads(raw), ensure_ascii=False))
        except (ValueError, TypeError, RecursionError):
            pass
    return forms


# ---------------------------------------------------------------------------
# Sensitive values
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"[^\s@<>\"'(),;:]+@[^\s@<>\"'(),;:]+\.[^\s@<>\"'(),;:]+")
_URL_RE = re.compile(r"https?://\S+")
_HOST_RE = re.compile(r"(?<![@\w])(?:[^\W_][\w\-]*\.)+(?:[^\W\d_]{2,63}|xn--[a-z0-9\-]+)\b")
_PATH_RE = re.compile(r"(?<![\w:/.])(?:~/|\.\./|\./|/|[a-z]:\\)[^\s\"'<>|?*]{2,}")
_IBAN_RE = re.compile(r"\b[a-z]{2}\d{2}[a-z0-9]{10,30}\b")
_PHONE_RE = re.compile(r"\+\d{7,}")
_NUMBER_RE = re.compile(r"\d{3,}")


def _host_forms(host: str) -> list[str]:
    forms = [host]
    try:
        if host.isascii():
            decoded = host.encode("ascii").decode("idna")
            if decoded != host:
                forms.append(decoded)
        else:
            forms.append(host.encode("idna").decode("ascii"))
    except (UnicodeError, ValueError):
        pass
    return forms


def _mask(s: str, rx: re.Pattern[str], sink: list[tuple[str, str]], kind: str) -> str:
    def repl(m: re.Match[str]) -> str:
        sink.append((kind, m.group(0)))
        return " "

    return rx.sub(repl, s)


def _leaf_values(leaf: str) -> list[SensitiveValue]:
    """The detector floor for one string leaf (detectors run on the normalised leaf)."""

    s = normalise(leaf[:_LEAF_MAX])
    found: list[tuple[str, str]] = []
    s = _mask(s, _EMAIL_RE, found, "email")
    s = _mask(s, _URL_RE, found, "url")
    s = _mask(s, _HOST_RE, found, "host")
    s = _mask(s, _PATH_RE, found, "path")
    s = _mask(s, _IBAN_RE, found, "number")
    s = _mask(s, _PHONE_RE, found, "phone")
    s = _mask(s, _NUMBER_RE, found, "number")

    out: list[SensitiveValue] = []
    for kind, text in found:
        if kind == "url":
            try:
                parts = urlsplit(text)
                host = (parts.hostname or "").strip(".")
            except ValueError:
                host = ""
            if not host:
                forms: list[str] = [text]
            else:
                path = parts.path.rstrip("/")
                forms = [h + path for h in _host_forms(host)]
        elif kind == "host":
            forms = _host_forms(text.strip("."))
        else:
            forms = [text]
        forms = [f for f in dict.fromkeys(forms) if len(f) >= _MIN_VALUE_LEN]
        if forms:
            out.append(SensitiveValue(kind=kind, forms=tuple(forms)))  # type: ignore[arg-type]
    return out


def sensitive_values(
    args: Mapping[str, Any], arg_policy: Mapping[str, ArgPolicy] | None
) -> list[SensitiveValue]:
    """Sensitive values in a call's arguments.

    Walks the string leaves (dicts and lists, depth up to 6, at most 64 leaves; later
    leaves are ignored). The top-level key is the policy key: ``closed_set`` leaves are
    skipped, ``sensitive`` leaves count whole as one ``declared`` value, every other leaf
    goes to the detector floor (emails, URLs, hosts, paths, phone numbers, numbers).
    """

    policy = arg_policy or {}
    values: list[SensitiveValue] = []
    budget = [_MAX_LEAVES]

    def walk(node: Any, key: str, depth: int) -> None:
        if budget[0] <= 0:
            return
        if isinstance(node, str):
            budget[0] -= 1
            mode = policy.get(key)
            if mode == "closed_set":
                return
            if mode == "sensitive":
                whole = normalise(node)
                if len(whole) >= _MIN_VALUE_LEN:
                    values.append(SensitiveValue(kind="declared", forms=(whole,)))
                return
            values.extend(_leaf_values(node))
            return
        if depth >= _MAX_DEPTH:
            return
        if isinstance(node, Mapping):
            for v in node.values():
                walk(v, key, depth + 1)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v, key, depth + 1)

    if isinstance(args, Mapping):
        for k, v in args.items():
            walk(v, str(k), 0)
    return values


def decide(
    tool: ToolSafety | None,
    args: Mapping[str, Any],
    provenance: TurnProvenance | None,
) -> TaintDecision:
    """Whether one chat tool call must be escalated to Ask. Order: not sensitive -> no;
    no provenance -> force; rule 1 (argument copied from outside text) -> force; rule 2
    (any outside text in the turn) -> force."""

    if tool is None or not tool.sensitive:
        return TaintDecision(False, None, ())
    values = sensitive_values(args if isinstance(args, Mapping) else {}, tool.arg_policy)
    kinds = tuple(sorted({v.kind for v in values}))
    if provenance is None:
        return TaintDecision(True, "no_provenance", kinds)
    for v in values:
        outside = any(provenance.contains_outside(f) for f in v.forms)
        if outside and not any(provenance.contains_member(f) for f in v.forms):
            return TaintDecision(True, "untrusted_argument", kinds)
    if provenance.has_outside:
        return TaintDecision(True, "untrusted_context", kinds)
    return TaintDecision(False, None, kinds)


# ---------------------------------------------------------------------------
# The result the model sees
# ---------------------------------------------------------------------------


def needs_approval_result(tool_name: str, reason: str, *, detail: str | None = None) -> str:
    """Fixed Core text for a call that was not run. ``tool_name`` is always a Core-known
    name; no argument value is echoed. ``detail`` (LUM-907) replaces the standard sentence
    where another surface says it differently; it must be Core text too."""

    return json.dumps(
        {
            "error": "needs_approval",
            "reason": reason,
            "tool": tool_name,
            "detail": detail if detail is not None else NEEDS_APPROVAL_DETAIL,
        }
    )


def is_permission_denied_result(text: Any) -> bool:
    """True when *text* is a JSON object with ``error == "Permission denied"`` (the payload
    ``run_tool`` builds for a connector in Ask mode). Never raises; no substring match."""

    if not isinstance(text, str) or '"Permission denied"' not in text:
        return False
    try:
        obj = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return False
    return isinstance(obj, dict) and obj.get("error") == "Permission denied"


def is_needs_approval_result(text: Any) -> bool:
    """True when *text* is a JSON object with ``error == "needs_approval"``. Never raises."""

    if not isinstance(text, str) or '"needs_approval"' not in text:
        return False
    try:
        obj = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return False
    return isinstance(obj, dict) and obj.get("error") == "needs_approval"
