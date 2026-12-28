# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat router: which path (on this computer or online) and which model answers.

One router decides this for every Lumogis Web chat request. It never sees text: it reads
where each piece of the request came from (a label per piece), the model the member
picked and the household and member privacy settings. Route records stay on the box and
are never sent in telemetry: which path a chat took, and why, says something about what
it was about.

Rules (agreed for slice 1):

0. Local only beats everything. If the household or the member is local only, everything
   is local: Auto, named models and "Ask online".
1. Auto, with cloud allowed: pick a candidate before gathering context, local first;
   gather the context; label each piece; if the candidate is online and any piece is kept
   local under Auto, switch to the local model and gather the context again with its
   budget. In slice 1 "online" happens only when the conversation is too long for the
   local model's ``context_budget``.
2. Kept local under Auto: ``email`` (Library documents filed from email, mailbox bodies),
   ``photo`` (the image and the text read from it), ``money`` and ``id_document`` (no
   source produces them yet), ``memory`` (session memory, knowledge-graph facts and
   ``query_entity`` results) and any piece with no label (plugin context, plugin and
   capability tool results). ``web`` (results of a web search the member asked for) is
   public text and is not kept local. History carries its turns' labels: an earlier turn that held
   a kept-local piece makes the history ``history_kept_local``; history the server cannot
   match to saved, labelled turns is ``unlabelled``.
3. A named cloud model turns Auto off. The request goes online as today; if it carries
   kept-local pieces the answer shows a warning icon and the audit row records
   ``member_choice: true``. Picking the model is the explicit step.
4. "Ask online" regenerates a local Auto answer through ``chat_cloud``; it counts as a
   named pick (rule 3).
5. Every answer shows its path.

Known slice-1 limit: a Library document whose *content* is sensitive (a scanned bank
statement uploaded by hand) is ``library`` and can go online under Auto. A content check
is what fixes that.

Every new context source must add its label in the same change. A source without one
counts as ``unlabelled``, so it is kept local.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from enum import Enum
from typing import TYPE_CHECKING
from typing import Iterable
from typing import Literal
from typing import Mapping

from services.external_document_index import EMAIL_ATTACHMENT_SCHEME
from services.external_document_index import PAPERLESS_SCHEME

import config
from services import context_budget

if TYPE_CHECKING:
    from services.llm_connector_map import CredentialSnapshot

_log = logging.getLogger(__name__)

AUTO_MODEL_ID = "auto"
# ``cleaned`` (LUM-1126): online, but only text with names and numbers hidden that the member
# approved. ``path_of`` never answers it; only ``services/cleaned_question.py`` makes one.
Path = Literal["local", "cloud", "cleaned"]


class NoLocalModel(Exception):
    """Auto has no on-box model to answer with (the route answers 503 ``no_local_model``)."""


class DataClass(str, Enum):
    """Where a piece of a chat request came from. The values are a stable contract."""

    typed = "typed"
    history = "history"
    history_kept_local = "history_kept_local"
    library = "library"
    attachment_text = "attachment_text"
    photo = "photo"
    email = "email"
    money = "money"
    id_document = "id_document"
    instructions = "instructions"
    memory = "memory"
    tool_result = "tool_result"
    web = "web"
    unlabelled = "unlabelled"


# In the order the reason is chosen: the first kept-local label present names it.
REASON_FOR: Mapping[DataClass, str] = {
    DataClass.email: "kept_local:email",
    DataClass.photo: "kept_local:photo",
    DataClass.history_kept_local: "kept_local:history",
    DataClass.memory: "kept_local:memory",
    DataClass.unlabelled: "kept_local:unlabelled",
    DataClass.money: "kept_local:money",
    DataClass.id_document: "kept_local:id_document",
}
KEPT_LOCAL_UNDER_AUTO: frozenset[DataClass] = frozenset(REASON_FOR)

REASON_CODES: tuple[str, ...] = (
    "local_first",
    "too_long_for_local",
    *REASON_FOR.values(),
    "ask_online",
    "named_model",
    "local_only_policy",
    "no_cloud_model",
    "privacy_fallback",
    "approved_cleaned",
)

_WITHHELD = "stays_on_this_computer"
# Built-in tools whose results come from Lumogis' own stores; anything else (a plugin
# tool, a capability tool) has no label.
_BUILTIN_TOOL_LABELS: Mapping[str, DataClass | None] = {
    "search_files": None,  # labelled per result path
    "read_file": None,  # no rule: it resolves its argument as a path under the ingest roots
    "query_entity": DataClass.memory,
    # House tools (house_state, house_timeline) are deliberately unlabelled, so a result is
    # kept local under Auto like any tool result without a label. LUM-950 adds
    # `DataClass.house` when house lines enter gathered context.
}


@dataclass(frozen=True)
class Candidate:
    requested: str
    auto: bool
    model: str
    path: Path
    reasons: tuple[str, ...]
    member_choice: bool


@dataclass(frozen=True)
class RouteDecision:
    requested: str
    auto: bool
    model: str
    path: Path
    reasons: tuple[str, ...]
    member_choice: bool
    counts: Mapping[str, int] = field(default_factory=dict)
    kept_local_seen: bool = False
    # Raw kept-local content went online (a later cleaned path will not set it).
    kept_local_sent: bool = False
    switched: bool = False
    # How many names and numbers were hidden (``cleaned`` only); never which.
    hidden_items: int = 0


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def _store():
    return config.get_metadata_store()


def classify_paths(paths: Iterable[str], *, user_id: str) -> dict[str, DataClass]:
    """Label each document path (one batched lookup per kind). Never raises.

    ``email-attachment://`` → ``email``. ``paperless://`` → ``email`` when its
    ``external_documents`` row is a mailbox body (``external_kind = 'email'``), ``library``
    for another kind, ``unlabelled`` when there is no row of the caller's or the lookup
    fails. A filed chat photo (anyone's ``chat_attachments`` row, ``kind =
    'image'``, names the path) → ``photo``. Anything else → ``library``; a failed photo
    lookup makes those ``unlabelled``.
    """
    unique = [p for p in dict.fromkeys(paths) if isinstance(p, str)]
    out: dict[str, DataClass] = {}
    paperless: list[str] = []
    plain: list[str] = []
    for p in unique:
        if p.startswith(EMAIL_ATTACHMENT_SCHEME):
            out[p] = DataClass.email
        elif p.startswith(PAPERLESS_SCHEME):
            paperless.append(p)
        else:
            plain.append(p)
    if paperless:
        try:
            rows = _store().fetch_all(
                # SCOPE-EXEMPT: the caller's own ingest bookkeeping; never content.
                "SELECT logical_path, external_kind FROM external_documents "
                "WHERE user_id = %s AND logical_path = ANY(%s)",
                (user_id, paperless),
            )
            kinds: dict[str, set[str]] = {}
            for r in rows:
                kinds.setdefault(r["logical_path"], set()).add(r["external_kind"])
            for p in paperless:
                found = kinds.get(p)
                if not found:
                    out[p] = DataClass.unlabelled
                elif "email" in found:
                    out[p] = DataClass.email
                else:
                    out[p] = DataClass.library
        except Exception as exc:  # noqa: BLE001 - fail closed: kept local
            _log.warning("routing: external document lookup failed (%s)", type(exc).__name__)
            for p in paperless:
                out[p] = DataClass.unlabelled
    if plain:
        try:
            rows = _store().fetch_all(
                # SCOPE-EXEMPT: any member's row, as a shared photo stays a photo. The
                # caller got these paths through visibility; only a label comes back.
                "SELECT stored_path FROM chat_attachments "
                "WHERE kind = 'image' AND stored_path = ANY(%s)",
                (plain,),
            )
            photos = {r["stored_path"] for r in rows}
            for p in plain:
                out[p] = DataClass.photo if p in photos else DataClass.library
        except Exception as exc:  # noqa: BLE001 - fail closed: kept local
            _log.warning("routing: photo lookup failed (%s)", type(exc).__name__)
            for p in plain:
                out[p] = DataClass.unlabelled
    return out


def history_label(user_id: str, conversation_id: str | None, history: list[dict]) -> DataClass:
    """The label the request's history carries (one indexed query). Never raises.

    Empty history → ``history``. No conversation → ``unlabelled``. Otherwise the saved
    assistant rows of this caller's conversation (every version): any that held a
    kept-local piece → ``history_kept_local``; any with no route (saved before routing,
    or seeded) or fewer saved answers than the history's → ``unlabelled``; else
    ``history``. A store error → ``unlabelled``.
    """
    if not history:
        return DataClass.history
    if not conversation_id:
        return DataClass.unlabelled
    try:
        rows = _store().fetch_all(
            # SCOPE-EXEMPT: owner-keyed read of the caller's own answers' route flags.
            "SELECT route_path, route_kept_local_seen FROM web_messages "
            "WHERE user_id = %s AND conversation_id = %s::uuid AND role = 'assistant'",
            (user_id, conversation_id),
        )
    except Exception as exc:  # noqa: BLE001 - fail closed: kept local
        _log.warning("routing: history label lookup failed (%s)", type(exc).__name__)
        return DataClass.unlabelled
    if any(r.get("route_kept_local_seen") for r in rows):
        return DataClass.history_kept_local
    if any(r.get("route_path") is None for r in rows):
        return DataClass.unlabelled
    answers = sum(1 for m in history if m.get("role") == "assistant")
    if len(rows) < answers:
        return DataClass.unlabelled
    return DataClass.history


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


def path_of(model: str, *, cache: dict[str, str]) -> Path:
    """``"local"`` only for an on-box model (``is_on_box_local``), memoised per request.

    Stricter than privacy mode's ``is_local_model`` on purpose: a hosted Ollama is
    ``"cloud"``. The difference only ever fails toward "cloud".
    """
    if model not in cache:
        from services.task_models import is_on_box_local

        try:
            cache[model] = "local" if is_on_box_local(model) else "cloud"
        except Exception:  # noqa: BLE001
            cache[model] = "cloud"
    return cache[model]  # type: ignore[return-value]


def _enabled(
    name: str, user_id: str, *, credentials_present: CredentialSnapshot | None = None
) -> bool:
    """Enabled for the member. Callers have already settled privacy (a local model, or
    cloud allowed), so no privacy read is made here."""
    try:
        hint = (
            {"_credentials_present": credentials_present} if credentials_present is not None else {}
        )
        return config.is_model_enabled(name, user_id=user_id, _privacy_blocks_remote=False, **hint)
    except Exception:  # noqa: BLE001
        return False


def _all_model_names() -> list[str]:
    try:
        return list(config.get_all_models_config())
    except Exception as exc:  # noqa: BLE001
        _log.warning("routing: model list unavailable (%s)", type(exc).__name__)
        return []


def _household_default() -> str | None:
    """The stored household default model (the privacy fallback's first choice), or None."""
    from services.default_model import household_default_model

    try:
        return household_default_model(fallback=False)
    except Exception as exc:  # noqa: BLE001
        _log.warning("routing: household default unavailable (%s)", type(exc).__name__)
        return None


def _blocks_remote(user_id: str, hint: bool | None) -> bool:
    if hint is not None:
        return hint
    from services.privacy_mode import blocks_remote_models

    try:
        return blocks_remote_models(user_id)
    except Exception:  # noqa: BLE001 - unknown policy: treat as local only
        return True


def resolve_chat_local(user_id: str, *, cache: dict[str, str]) -> str | None:
    """The on-box model Auto answers with, or ``None``. Never a hosted Ollama.

    The first ``tasks: chat_local`` entry enabled for the member and on the box; else the
    household default model if it is on the box and enabled (as the privacy fallback
    picks it); else the first enabled on-box model in ``models.yaml`` order. Makes no
    privacy read (a local model is never blocked by it).
    """
    from services.task_models import configured_list

    def usable(name: str | None) -> bool:
        return bool(
            name
            and name != AUTO_MODEL_ID
            and path_of(name, cache=cache) == "local"
            and _enabled(name, user_id)
        )

    for name in configured_list("chat_local"):
        if usable(name):
            return config.canonical_model_name(name)
    default = _household_default()
    if usable(default):
        return default
    for name in _all_model_names():
        if usable(name):
            return name
    return None


def resolve_chat_cloud(
    user_id: str,
    *,
    cache: dict[str, str],
    blocks_remote: bool | None = None,
    credentials_present: CredentialSnapshot | None = None,
) -> str | None:
    """The online model Auto uses, or ``None``: the first enabled remote ``chat_cloud``
    entry, else the first enabled remote model in ``models.yaml`` order. ``None`` when
    the member is local only. ``blocks_remote`` and ``credentials_present`` are lookups
    the caller already made (``GET /models`` makes each once per request)."""
    from services.task_models import configured_list

    if _blocks_remote(user_id, blocks_remote):
        return None
    for name in (*configured_list("chat_cloud"), *_all_model_names()):
        if name != AUTO_MODEL_ID and path_of(name, cache=cache) == "cloud":
            if _enabled(name, user_id, credentials_present=credentials_present):
                return name
    return None


def auto_can_go_online(
    user_id: str,
    *,
    cache: dict[str, str],
    blocks_remote: bool | None = None,
    credentials_present: CredentialSnapshot | None = None,
) -> bool:
    """True when "Ask online" may be offered: cloud allowed and a cloud model usable."""
    return (
        resolve_chat_cloud(
            user_id,
            cache=cache,
            blocks_remote=blocks_remote,
            credentials_present=credentials_present,
        )
        is not None
    )


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


def _local_or_raise(user_id: str, cache: dict[str, str]) -> str:
    model = resolve_chat_local(user_id, cache=cache)
    if model is None:
        raise NoLocalModel()
    return model


def choose_candidate(
    requested: str,
    *,
    user_id: str,
    history_tokens: int,
    member_tokens: int,
    history_class: DataClass,
    route_hint: Literal["cloud"] | None,
    cache: dict[str, str],
) -> Candidate:
    """Pick the candidate before the context is gathered (rules 0, 1, 3 and 4).

    "Too long" compares the history's estimated tokens with the local model's plain-turn
    history share (:func:`services.context_budget.history_budget`), the same number the
    context builder trims to. Raises :class:`NoLocalModel` when Auto needs a local model
    and there is none.
    """
    from services.privacy_mode import blocks_remote_models

    if requested != AUTO_MODEL_ID:
        path = path_of(requested, cache=cache)
        return Candidate(
            requested=requested,
            auto=False,
            model=requested,
            path=path,
            reasons=("named_model",),
            member_choice=path == "cloud",
        )

    def local(*reasons: str) -> Candidate:
        return Candidate(
            requested=requested,
            auto=True,
            model=_local_or_raise(user_id, cache),
            path="local",
            reasons=reasons,
            member_choice=False,
        )

    def cloud(model: str, reason: str, *, member_choice: bool) -> Candidate:
        return Candidate(
            requested=requested,
            auto=True,
            model=model,
            path="cloud",
            reasons=(reason,),
            member_choice=member_choice,
        )

    if blocks_remote_models(user_id):
        return local("local_only_policy")
    if route_hint == "cloud":
        online = resolve_chat_cloud(user_id, cache=cache)
        if online is None:
            return local("no_cloud_model")
        return cloud(online, "ask_online", member_choice=True)
    local_model = _local_or_raise(user_id, cache)
    budget = context_budget.history_budget(local_model, member_tokens=member_tokens)
    too_long = history_tokens > budget
    if too_long and history_class not in KEPT_LOCAL_UNDER_AUTO:
        online = resolve_chat_cloud(user_id, cache=cache)
        if online is not None:
            return cloud(online, "too_long_for_local", member_choice=False)
        return local("no_cloud_model")
    reasons: tuple[str, ...] = ("local_first",)
    if too_long:
        reasons += (REASON_FOR[history_class],)
    return Candidate(
        requested=requested,
        auto=True,
        model=local_model,
        path="local",
        reasons=reasons,
        member_choice=False,
    )


def kept_local_label(counts: Mapping[str, int]) -> DataClass | None:
    """The first kept-local label with a non-zero count, in ``REASON_FOR`` order."""
    for label in REASON_FOR:
        if counts.get(label.value, 0) > 0:
            return label
    return None


def finalise(
    candidate: Candidate,
    counts: Mapping[str, int],
    *,
    user_id: str,
    effective_model: str,
    cache: dict[str, str],
) -> RouteDecision:
    """The decision after the context is gathered and labelled.

    An Auto candidate that is online and not the member's own pick switches to the local
    model when a kept-local piece is present (``switched``; the caller then resolves the
    local model and gathers the context again). "Ask online" is never switched (rule 4 =
    rule 3). When privacy mode ran another model (``effective_model``), the path follows
    that model and the reason is ``privacy_fallback``.
    """
    counts = {str(k): int(v) for k, v in counts.items() if int(v) > 0}
    first = kept_local_label(counts)
    decision = RouteDecision(
        requested=candidate.requested,
        auto=candidate.auto,
        model=candidate.model,
        path=candidate.path,
        reasons=candidate.reasons,
        member_choice=candidate.member_choice,
        counts=counts,
        kept_local_seen=first is not None,
    )
    if candidate.auto and not candidate.member_choice and candidate.path == "cloud" and first:
        return replace(
            decision,
            model=_local_or_raise(user_id, cache),
            path="local",
            reasons=candidate.reasons + (REASON_FOR[first],),
            switched=True,
        )
    if effective_model != candidate.model:
        decision = replace(
            decision,
            model=effective_model,
            path=path_of(effective_model, cache=cache),
            reasons=candidate.reasons + ("privacy_fallback",),
            member_choice=False,
        )
    return replace(decision, kept_local_sent=decision.path == "cloud" and decision.kept_local_seen)


def with_counts(decision: RouteDecision, counts: Mapping[str, int]) -> RouteDecision:
    """``decision`` with the counts of a second gathering (after a switch)."""
    counts = {str(k): int(v) for k, v in counts.items() if int(v) > 0}
    seen = kept_local_label(counts) is not None
    return replace(
        decision,
        counts=counts,
        kept_local_seen=seen,
        kept_local_sent=decision.path == "cloud" and seen,
    )


def add_count(counts: dict[str, int], label: DataClass | str, n: int = 1) -> None:
    """Add ``n`` pieces of ``label`` to ``counts`` (string keys)."""
    if n > 0:
        key = label.value if isinstance(label, DataClass) else str(label)
        counts[key] = counts.get(key, 0) + n


# ---------------------------------------------------------------------------
# Tool results
# ---------------------------------------------------------------------------


class ToolRouteGuard:
    """Per request: labels tool results, and withholds kept-local ones when needed.

    ``withhold`` is true only for an Auto request that went online without the member's
    own pick: a kept-local tool result is then replaced by a ``withheld`` marker before
    the model sees it. ``seen_kept_local`` notes that a tool returned a kept-local piece
    (saved on the answer, so a later turn's history carries it).
    """

    def __init__(self, *, withhold: bool) -> None:
        self.withhold = withhold
        self.seen_kept_local = False

    @classmethod
    def for_decision(cls, decision: RouteDecision) -> "ToolRouteGuard":
        return cls(
            withhold=decision.auto and not decision.member_choice and decision.path == "cloud"
        )

    def apply(self, tool_name: str, raw: str, *, user_id: str) -> str:
        if tool_name == "search_files":
            return self._search_files(raw, user_id=user_id)
        if tool_name == "read_file":
            return raw
        label = _BUILTIN_TOOL_LABELS.get(tool_name) or DataClass.unlabelled
        if label in KEPT_LOCAL_UNDER_AUTO:
            self.seen_kept_local = True
            if self.withhold:
                return json.dumps({"withheld": _WITHHELD})
        return raw

    def _search_files(self, raw: str, *, user_id: str) -> str:
        try:
            body = json.loads(raw)
        except (TypeError, ValueError):
            return raw  # not the result shape (a redacted result, an error string)
        if not (
            isinstance(body, dict)
            and isinstance(body.get("results"), list)
            and "count" in body
            and body["results"]
        ):
            return raw
        results = body["results"]
        paths = [r.get("path") for r in results if isinstance(r, dict)]
        labels = classify_paths([p for p in paths if isinstance(p, str)], user_id=user_id)
        kept: list[object] = []
        changed = False
        for r in results:
            path = r.get("path") if isinstance(r, dict) else None
            label = labels.get(path, DataClass.unlabelled) if isinstance(path, str) else None
            if label is None or label in KEPT_LOCAL_UNDER_AUTO:
                self.seen_kept_local = True
                if self.withhold:
                    kept.append({"path": "", "withheld": _WITHHELD})
                    changed = True
                    continue
            kept.append(r)
        if not changed:
            return raw
        return json.dumps({**body, "results": kept})


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


def record_route(
    decision: RouteDecision,
    *,
    user_id: str,
    surface: Literal["web", "openai_compat"],
) -> None:
    """One content-free ``chat_route`` audit row. Never raises.

    The row holds the path, the labels' counts and the model, never the text, the file
    paths or the conversation id.

    NOTE: this writes one ``audit_log`` row per chat turn that reached the model, about
    200 turns a day is about 73k rows a year, served by ``idx_audit_user_time``. Check
    whether ``audit_log`` has retention before this volume matters (LUM-1038 follow-up).
    The weekly reader is ``services/online_activity.py``; the keys ``path``, ``model`` and
    ``counts`` are read there, so change them together. The row is written before the model
    call, so the weekly count includes attempts that then failed.
    """
    try:
        from actions.audit import write_audit
        from models.actions import AuditEntry

        summary = json.dumps(
            {
                "path": str(decision.path),
                "auto": bool(decision.auto),
                "model": str(decision.model),
                "requested": str(decision.requested),
                "reasons": [str(r) for r in decision.reasons],
                "counts": {str(k): int(v) for k, v in decision.counts.items()},
                "member_choice": bool(decision.member_choice),
                "kept_local_sent": bool(decision.kept_local_sent),
                "switched": bool(decision.switched),
                "surface": str(surface),
                **(
                    {"hidden_items": int(decision.hidden_items)}
                    if decision.path == "cleaned"
                    else {}
                ),
            }
        )
        write_audit(
            AuditEntry(
                action_name="chat_route",
                connector="llm",
                mode="router",
                user_id=user_id,
                input_summary=summary,
                result_summary="",
            )
        )
    except Exception as exc:  # noqa: BLE001 - the answer continues
        _log.warning("routing: chat_route audit failed (%s)", type(exc).__name__)


def route_dto_fields(decision: RouteDecision) -> dict:
    """The route as the client sees it (``ChatRouteDTO`` fields)."""
    return {
        "path": decision.path,
        "auto": decision.auto,
        "model": decision.model,
        "reasons": list(decision.reasons),
        "kept_local_sent": decision.kept_local_sent,
        **({"hidden_items": decision.hidden_items} if decision.path == "cleaned" else {}),
    }
