# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One helper for every background model task that answers in JSON (LUM-975).

``structured_call`` asks the model (optionally with a grammar built from the task's Pydantic
reply model, on Ollama only), checks for a cut-off reply, parses leniently, validates, retries
the way the task retried before, and returns a typed :class:`StructuredResult`. It never raises
for a provider, parse or validation failure, and never touches the circuit breaker: validation
runs after ``chat()`` returned, so a bad reply can never open a member's chat circuit.

Outcomes are counted in-process per ``(task, model, outcome)`` and shown, read-only, on the
admin diagnostics API. **No reply text, prompt text or Pydantic input value is ever logged or
counted.** The grammar, the enums and the parse order narrow what a model (or an injected
instruction) can emit; they are **not a security boundary**, and the Python backstops at the
call sites (``RELATION_TYPES``, ``known_uids``, ``finalize``) must stay.

``structured_call`` does not resolve models. Call sites keep their own model resolution and
pass the provider and the resolved model name.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import threading
from collections.abc import Callable
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Generic
from typing import Literal
from typing import TypeVar

from models.structured_tasks import TASK_SCHEMAS
from models.structured_tasks import ArrayEnvelope
from pydantic import BaseModel
from pydantic import ValidationError
from services.llm_json import json_values
from services.llm_json import strip_code_fence
from services.model_errors import is_model_gone

from services import llm_truncation

_log = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)

Outcome = Literal[
    "ok", "invalid_json", "schema_mismatch", "truncated", "timeout", "unavailable", "error"
]
Retry = Literal["none", "resample", "reask"]

REASK_REPLY_CHARS = 1_000
REASK_MAX_ERRORS = 10
# Input headroom a budget-filling call site keeps free only while its retry is "reask".
REASK_RESERVE_TOKENS = 400
MAX_ENUM_VALUES = 64
MAX_ENUM_VALUE_CHARS = 200
MAX_COUNTER_KEYS = 256


# -- Result ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class StructuredResult(Generic[M]):
    ok: bool
    reason: Outcome
    model: str
    # value and text are never printed: a repr, f-string or pytest diff of a result must not
    # carry model content.
    value: M | None = field(default=None, repr=False)
    text: str = field(default="", repr=False)
    attempts: int = 0  # model calls made; 0 for parse_structured
    schema_rejected: bool = False  # the adapter dropped the grammar after a server error
    constrained: bool = False  # a schema was sent
    # ok, but the value carried none of the schema's declared top-level keys (possible only
    # for the all-optional schemas): today's code returns the same thing, now visible.
    empty: bool = False
    error_type: str | None = None  # a class name, never content
    model_gone: bool = False  # the provider said the model is not offered (``reason`` "error")


# -- Grammar-safe schemas ----------------------------------------------------------------------

_NUMBER_BOUNDS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
_DROPPED_KEYS = ("format", "description", "default", "examples")
_SCHEMA_VALUE_KEYS = ("items", "additionalProperties")
_SCHEMA_LIST_KEYS = ("anyOf", "oneOf", "allOf", "prefixItems")


def _inline(node: Any, defs: dict, stack: tuple[str, ...]) -> Any:
    """Replace every ``$ref`` with the definition it names (a recursive model raises)."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.rsplit("/", 1)[-1]
            if name in stack:
                raise ValueError(f"recursive schema {name!r} cannot become a grammar")
            return _inline(copy.deepcopy(defs[name]), defs, stack + (name,))
        return {k: _inline(v, defs, stack) for k, v in node.items()}
    if isinstance(node, list):
        return [_inline(v, defs, stack) for v in node]
    return node


def _clean(node: dict, *, top: bool = False) -> dict:
    """Apply the grammar-safe rules to one schema node, structurally."""
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED_KEYS or (key == "title" and not top):
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {name: _clean(sub) for name, sub in value.items()}
        elif key in _SCHEMA_VALUE_KEYS and isinstance(value, dict):
            out[key] = _clean(value)
        elif key in _SCHEMA_LIST_KEYS and isinstance(value, list):
            out[key] = [_clean(sub) if isinstance(sub, dict) else sub for sub in value]
        else:
            out[key] = value
    if out.get("type") == "number":
        for bound in _NUMBER_BOUNDS:
            out.pop(bound, None)
    if out.get("type") == "string" and "maxLength" not in out and "enum" not in out:
        out["maxLength"] = 200
    if isinstance(out.get("properties"), dict):
        # Intended: a constrained model always emits every field, in the declared order. Python
        # keeps its defaults for the unconstrained path.
        out["required"] = list(out["properties"])
    return out


@functools.lru_cache(maxsize=None)
def _base_schema(model_cls: type[BaseModel]) -> dict:
    schema = model_cls.model_json_schema(mode="validation")
    defs = schema.pop("$defs", {})
    schema = _clean(_inline(schema, defs, ()), top=True)
    if schema.get("type") != "object":
        raise ValueError(f"{model_cls.__name__}: a grammar's top level must be an object")
    return schema


def schema_for(model_cls: type[BaseModel], *, patch: Callable[[dict], None] | None = None) -> dict:
    """The grammar-safe JSON schema of ``model_cls``, as a fresh copy.

    ``patch`` mutates the finished copy (per-call enums). The unpatched schema is built once
    per class; every return is a deep copy, so no caller can corrupt the cache.
    """
    schema = copy.deepcopy(_base_schema(model_cls))
    if patch is not None:
        patch(schema)
    return schema


def enum_or_none(values: Iterable[str]) -> list[str] | None:
    """A sorted enum for a per-call grammar, or ``None`` when it is not worth sending.

    Sent only with 1 to ``MAX_ENUM_VALUES`` values, each at most ``MAX_ENUM_VALUE_CHARS``
    characters. Otherwise the field stays a plain capped string and the call site's Python
    backstop decides, as it does today.
    """
    unique = sorted({v for v in values if isinstance(v, str)})
    if not unique or len(unique) > MAX_ENUM_VALUES:
        return None
    if any(len(v) > MAX_ENUM_VALUE_CHARS for v in unique):
        return None
    return unique


def restrict_string(prop: dict, values: Iterable[str], *, fallback_max_length: int | None = None):
    """Per-call patch helper: make property schema ``prop`` an enum of ``values`` if allowed.

    With an enum the ``maxLength`` goes (a longer name in the enum must stay emittable).
    Without one the field is a plain string capped at ``fallback_max_length`` (default: its
    existing cap, else 200). Values are never put into text; the request serialiser escapes
    them.
    """
    enum = enum_or_none(values)
    if enum is not None:
        prop["enum"] = enum
        prop.pop("maxLength", None)
        return
    prop.pop("enum", None)
    cap = fallback_max_length if fallback_max_length is not None else prop.get("maxLength", 200)
    prop["maxLength"] = max(1, min(int(cap), 1_000))


def assert_grammar_safe(schema: dict) -> None:
    """Raise ``ValueError`` naming the first JSON pointer that breaks a grammar rule."""
    if schema.get("type") != "object":
        raise ValueError("/: top level must be an object")

    def walk(node: Any, path: str) -> None:
        if isinstance(node, list):
            for i, sub in enumerate(node):
                walk(sub, f"{path}/{i}")
            return
        if not isinstance(node, dict):
            return
        for forbidden in ("$ref", "$defs", "format"):
            if forbidden in node:
                raise ValueError(f"{path or '/'}: {forbidden} is not allowed")
        kind = node.get("type")
        if kind == "array" and "maxItems" not in node:
            raise ValueError(f"{path or '/'}: array without maxItems")
        if kind == "string" and "maxLength" not in node and "enum" not in node:
            raise ValueError(f"{path or '/'}: string without maxLength or enum")
        if kind == "number" and any(b in node for b in _NUMBER_BOUNDS):
            raise ValueError(f"{path or '/'}: number bounds are not allowed")
        if "properties" in node and any(k in node for k in ("anyOf", "oneOf", "allOf")):
            raise ValueError(f"{path or '/'}: properties beside anyOf/oneOf/allOf")
        pattern = node.get("pattern")
        if isinstance(pattern, str) and not (pattern.startswith("^") and pattern.endswith("$")):
            raise ValueError(f"{path or '/'}: unanchored pattern")
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                for name, sub in value.items():
                    walk(sub, f"{path}/properties/{name}")
            elif key in _SCHEMA_VALUE_KEYS or key in _SCHEMA_LIST_KEYS:
                walk(value, f"{path}/{key}")

    walk(schema, "")


# -- Parsing -----------------------------------------------------------------------------------


@dataclass
class _Parsed:
    reason: Outcome
    value: BaseModel | None = None
    empty: bool = False
    error_type: str | None = None
    problems: list[str] = field(default_factory=list)


def _check_registered(task: str, schema: type[BaseModel]) -> None:
    if TASK_SCHEMAS.get(task) is not schema:
        raise ValueError(f"{task!r}: schema is not the one registered for this task")


def _carries_declared_key(schema: type[BaseModel], value: Any) -> bool:
    if isinstance(value, list):
        return issubclass(schema, ArrayEnvelope)
    return isinstance(value, dict) and any(k in value for k in schema.model_fields)


def _problems(exc: Exception) -> list[str]:
    if isinstance(exc, ValidationError):
        out = []
        for err in exc.errors(include_input=False, include_url=False)[:REASK_MAX_ERRORS]:
            loc = ".".join(str(p) for p in err.get("loc", ())) or "reply"
            out.append(f"{loc}: {err.get('msg', 'invalid')}")
        return out
    return ["reply: invalid"]


def _candidates(text: str, salvage: Callable[[str], Any] | None):
    """Yield parsed values, producer by producer, lazily (each is validated before the next)."""
    stripped = strip_code_fence(text)
    try:
        yield json.loads(stripped)
    except (ValueError, RecursionError):  # RecursionError: a reply nested thousands deep
        pass
    values = json_values(text)
    yield from (v for v in values if not isinstance(v, list))
    if salvage is not None:
        try:
            salvaged = salvage(text)
        except (ValueError, RecursionError):
            salvaged = None
        if salvaged:
            yield salvaged
    # A bare list found inside other text comes last: when an enclosing array is broken, the
    # well-formed lists nested in its items (``"aliases": ["A"]``) are returned as values too,
    # and one of them would otherwise shadow the salvage of the items around the slip.
    yield from (v for v in values if isinstance(v, list))


def _parse(text: str, schema: type[M], salvage: Callable[[str], Any] | None) -> _Parsed:
    yielded = False
    first_problems: list[str] = []
    first_error: str | None = None
    fallback: _Parsed | None = None
    for value in _candidates(text or "", salvage):
        yielded = True
        try:
            validated = schema.model_validate(value)
        except Exception as exc:  # noqa: BLE001 - any validator failure is a mismatch
            if not first_problems:
                first_problems = _problems(exc)
                first_error = (
                    "ValidationError" if isinstance(exc, ValidationError) else type(exc).__name__
                )
            continue
        if _carries_declared_key(schema, value):
            return _Parsed("ok", validated)
        if fallback is None:
            fallback = _Parsed("ok", validated, empty=True)
    if fallback is not None:
        return fallback
    if not yielded:
        return _Parsed("invalid_json", error_type="JSONDecodeError", problems=["not valid JSON"])
    return _Parsed("schema_mismatch", error_type=first_error, problems=first_problems)


def parse_structured(
    text: str,
    schema: type[M],
    *,
    task: str,
    model: str,
    salvage: Callable[[str], Any] | None = None,
    record: bool = True,
) -> StructuredResult[M]:
    """Parse and validate ``text`` as ``schema``; no model call.

    Producers run in order and each value is validated before the next is tried: the whole
    text, each top-level object in text order (the rule the temporal parser shipped, because
    llama-class models append notes, sometimes holding JSON, after the answer), then
    ``salvage``, then any bare list found in the text. The first value that validates **and**
    carries a declared top-level key wins; if only key-less values validate (``{}`` for an
    all-optional schema) the first of those is returned with ``empty=True``.
    """
    _check_registered(task, schema)
    parsed = _parse(text, schema, salvage)
    result: StructuredResult[M] = StructuredResult(
        ok=parsed.reason == "ok",
        reason=parsed.reason,
        model=model,
        value=parsed.value,  # type: ignore[arg-type]
        text=text or "",
        empty=parsed.empty,
        error_type=parsed.error_type,
    )
    if record:
        _record(task, model, result, retried=False)
    return result


# -- Counting ----------------------------------------------------------------------------------

_counts: dict[tuple[str, str, str], dict[str, int]] = {}
_counts_lock = threading.Lock()


def _record(task: str, model: str, result: StructuredResult, *, retried: bool) -> None:
    # ``model`` is always a resolved alias from task_models or the follow-ups route's
    # _check_model, never a free string; the key cap below is the backstop.
    with _counts_lock:
        key = (task, model, result.reason)
        # The cap is on real model keys; "other" rows are one per (task, outcome).
        if key not in _counts and len(_counts) >= MAX_COUNTER_KEYS:
            key = (task, "other", result.reason)
        row = _counts.setdefault(
            key, {"count": 0, "retried": 0, "schema_rejected": 0, "constrained": 0, "empty": 0}
        )
        row["count"] += 1
        row["retried"] += int(retried)
        row["schema_rejected"] += int(result.schema_rejected)
        row["constrained"] += int(result.constrained)
        row["empty"] += int(result.empty)


def snapshot() -> dict[tuple[str, str, str], dict[str, int]]:
    """A copy of every counter row, keyed ``(task, model, outcome)``."""
    with _counts_lock:
        return {k: dict(v) for k, v in _counts.items()}


def counts_for_task(task: str) -> list[dict[str, Any]]:
    """Rows for one task, sorted by model then outcome.

    **Retry success rate** for a task and model = ``ok.retried / Σ(row.retried over all
    outcomes)``: of the final outcomes that came after a second attempt, how many were ok.
    """
    with _counts_lock:
        rows = [
            {"model": m, "outcome": o, **dict(cols)}
            for (t, m, o), cols in _counts.items()
            if t == task
        ]
    return sorted(rows, key=lambda r: (r["model"], r["outcome"]))


def reset_counts() -> None:
    with _counts_lock:
        _counts.clear()


# -- Calling the model -------------------------------------------------------------------------

_PROVIDER_MODULES = (
    "openai",
    "anthropic",
    "httpx",
    "services.circuit_breaker",
    "services.egress_guard",
)
_TIMEOUT_NAMES = {"APITimeoutError", "TimeoutException", "TimeoutError"}
_UNAVAILABLE_NAMES = {
    "APIConnectionError",
    "ConnectError",
    "CircuitOpenError",
    "EgressBlockedError",
}


def classify_failure(exc: BaseException) -> tuple[Outcome, bool]:
    """(outcome, from_a_provider). By class name over the MRO, timeout first.

    The OpenAI and Anthropic SDKs both make ``APITimeoutError`` a subclass of
    ``APIConnectionError``, so the order matters; by name, neither SDK is imported here.
    """
    mro = type(exc).__mro__
    names = {c.__name__ for c in mro}
    from_provider = any(
        c.__module__ == p or c.__module__.startswith(p + ".")
        for c in mro
        for p in _PROVIDER_MODULES
    ) or isinstance(exc, TimeoutError)
    if names & _TIMEOUT_NAMES:
        return "timeout", from_provider
    if names & _UNAVAILABLE_NAMES:
        return "unavailable", from_provider
    return "error", from_provider


def _failure_log(
    task: str, model: str, result: StructuredResult, retry: str, *, level: int = logging.WARNING
) -> None:
    _log.log(
        level,
        "llm_structured_failed: task=%s model=%s reason=%s attempts=%d constrained=%s "
        "retry=%s error=%s",
        task,
        model,
        result.reason,
        result.attempts,
        str(result.constrained).lower(),
        retry,
        result.error_type or "none",
    )


def _reask_messages(messages: list[dict], reply: str, problems: list[str]) -> list[dict]:
    correction = "Your reply was not valid. Reply again with the corrected JSON only."
    if problems:
        correction += " Problems: " + "; ".join(problems[:REASK_MAX_ERRORS])
    return [
        *messages,
        # Some providers refuse an empty assistant turn.
        {"role": "assistant", "content": (reply or "")[:REASK_REPLY_CHARS] or "(no reply)"},
        {"role": "user", "content": correction},
    ]


def structured_call(
    task: str,
    schema: type[M],
    *,
    provider: Any,
    model: str,
    messages: list[dict],
    system: str | None,
    max_tokens: int,
    temperature: float | None = None,
    constrain: bool = True,
    schema_patch: Callable[[dict], None] | None = None,
    salvage: Callable[[str], Any] | None = None,
    parse_cut_off: bool = False,
    retry: Retry = "none",
    thinking: bool | None = None,
) -> StructuredResult[M]:
    """Run one JSON model task to a typed, validated, counted result.

    Never raises on a provider, parse or validation failure (a bad ``schema`` or an
    unregistered ``task`` is a programming error and does). ``retry`` applies only after
    ``invalid_json`` / ``schema_mismatch``, never after a cut-off or an exception: ``"none"``
    is one call, ``"resample"`` the same request once more, ``"reask"`` a turn that quotes the
    validation problems. A reply cut off at ``max_tokens`` is never parsed (ADR 283) unless
    ``parse_cut_off`` is set, in which case it is parsed once and ``truncated`` if that fails.
    """
    _check_registered(task, schema)
    sent_schema = schema_for(schema, patch=schema_patch) if constrain else None
    constrained = sent_schema is not None
    extra: dict[str, Any] = {}
    if temperature is not None:
        extra["temperature"] = temperature
    if sent_schema is not None:
        extra["response_schema"] = sent_schema
    if thinking is not None:
        extra["thinking"] = thinking

    call_messages = messages
    schema_rejected = False
    attempts = 0
    for attempt in (1, 2):
        attempts += 1
        retried = attempt == 2

        def finish(
            reason: Outcome,
            *,
            value=None,
            text="",
            empty=False,
            error_type=None,
            level=logging.WARNING,
            model_gone=False,
        ) -> StructuredResult[M]:
            result: StructuredResult[M] = StructuredResult(
                ok=reason == "ok",
                reason=reason,
                model=model,
                value=value,
                text=text,
                attempts=attempts,
                schema_rejected=schema_rejected,
                constrained=constrained,
                empty=empty,
                error_type=error_type,
                model_gone=model_gone,
            )
            _record(task, model, result, retried=retried)
            if not result.ok:
                _failure_log(task, model, result, retry, level=level)
            elif retried:
                _log.info(
                    "llm_structured_retried: task=%s model=%s retry=%s ok=true", task, model, retry
                )
            return result

        try:
            response = provider.chat(
                messages=call_messages, system=system, max_tokens=max_tokens, **extra
            )
        except Exception as exc:  # noqa: BLE001 - classified, never raised to the caller
            # Imported here: this module stays free of the policy's own imports.
            from services.privacy_mode import PrivacyModeBlocked

            if isinstance(exc, PrivacyModeBlocked):
                # The privacy level refused the call; nothing was sent (LUM-1125).
                return finish("error", error_type=type(exc).__name__)
            reason, from_provider = classify_failure(exc)
            if reason == "error" and not from_provider:
                # A programming error (say a wrapper that does not take a keyword): counted,
                # but loud. The message is logged; it carries no reply text.
                _log.error(
                    "llm_structured_failed: task=%s model=%s error=%s message=%s — a bug, "
                    "not a model failure",
                    task,
                    model,
                    type(exc).__name__,
                    str(exc)[:200],
                )
                return finish("error", error_type=type(exc).__name__, level=logging.DEBUG)
            return finish(reason, error_type=type(exc).__name__, model_gone=is_model_gone(exc))

        schema_rejected = schema_rejected or getattr(response, "schema_rejected", False) is True
        text = getattr(response, "text", "") or ""
        cut_off = llm_truncation.is_cut_off(response)
        if cut_off and not parse_cut_off:
            return finish("truncated", text=text)
        parsed = _parse(text, schema, salvage)
        if parsed.reason == "ok":
            return finish("ok", value=parsed.value, text=text, empty=parsed.empty)
        if cut_off:
            return finish("truncated", text=text, error_type=parsed.error_type)
        if attempt == 1 and retry != "none":
            if retry == "reask":
                call_messages = _reask_messages(messages, text, parsed.problems)
            continue
        return finish(parsed.reason, text=text, error_type=parsed.error_type)
    raise AssertionError("unreachable")  # pragma: no cover
