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
   is local: Auto, named models and "Ask online". "Answer at home" is local for that turn,
   and marks the answer so that Auto keeps the chat here afterwards; "Ask online" and a
   model picked by name in a later turn stay the member's choice.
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
6. A home without a local model: Auto answers online, without the looked-up pieces rule 2
   keeps here. It refuses rather than sending a chat that already holds something of that
   kind, and it never goes online while it cannot tell whether there is a local model.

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
from pathlib import Path as FilePath
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from typing import Iterable
from typing import Literal
from typing import Mapping

import ollama_client
from services.external_document_index import EMAIL_ATTACHMENT_SCHEME
from services.external_document_index import IMPORTED_SCHEME
from services.external_document_index import PAPERLESS_SCHEME

import config
from services import context_budget
from services import standard_model

if TYPE_CHECKING:
    from services.llm_connector_map import CredentialSnapshot

_log = logging.getLogger(__name__)

AUTO_MODEL_ID = "auto"
# ``cleaned`` (LUM-1126): online, but only text with names and numbers hidden that the member
# approved. ``path_of`` never answers it; only ``services/cleaned_question.py`` makes one.
Path = Literal["local", "cloud", "cleaned"]


class NoLocalModel(Exception):
    """Auto has no on-box model to answer with (the route answers 503 ``code``)."""

    code = "no_local_model"


class KeptLocalNeedsModel(Exception):
    """Something here stays on this computer, and there is no model here to read it."""

    code = "kept_local_needs_local_model"


class LocalAiUnreachable(Exception):
    """Whether this home has a local model can't be told now, so nothing goes online."""

    code = "local_ai_unreachable"


NO_ANSWER = (NoLocalModel, KeptLocalNeedsModel, LocalAiUnreachable)
# The model name of an answer Core wrote itself (LUM-1198, LUM-1143).
CORE_MODEL = "Lumogis"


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
    "no_local_model",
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
    # Auto went online because this home has no local model.
    no_local: bool = False
    # The member pressed "Answer at home": Auto keeps the whole chat here from now on.
    stay_home: bool = False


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
    no_local: bool = False


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def _store():
    return config.get_metadata_store()


def classify_paths(paths: Iterable[str], *, user_id: str) -> dict[str, DataClass]:
    """Label each document path (one batched lookup per kind). Never raises.

    ``imported://`` with a picture's suffix → ``photo`` (no attachment row came with it).
    ``email-attachment://`` → ``email``. ``paperless://`` → ``email`` when its
    ``external_documents`` row is a mailbox body (``external_kind = 'email'``), ``library``
    for another kind, ``unlabelled`` when there is no row of the caller's or the lookup
    fails. A filed chat photo (anyone's ``chat_attachments`` row, ``kind =
    'image'``, names the path) → ``photo``. Anything else → ``library``; a failed photo
    lookup makes those ``unlabelled``.
    """
    from services.chat_attachments import _IMAGE_SUFFIXES

    unique = [p for p in dict.fromkeys(paths) if isinstance(p, str)]
    out: dict[str, DataClass] = {}
    paperless: list[str] = []
    plain: list[str] = []
    for p in unique:
        if p.startswith(EMAIL_ATTACHMENT_SCHEME):
            out[p] = DataClass.email
        elif p.startswith(PAPERLESS_SCHEME):
            paperless.append(p)
        elif p.startswith(IMPORTED_SCHEME) and PurePosixPath(p).suffix.lower() in _IMAGE_SUFFIXES:
            out[p] = DataClass.photo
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

    Stricter than privacy mode's ``is_local_model`` on purpose: an ``OLLAMA_URL`` outside
    the house is ``"cloud"`` here. The difference only ever fails toward "cloud".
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


def _all_models() -> dict:
    try:
        return config.get_all_models_config()
    except Exception as exc:  # noqa: BLE001
        _log.warning("routing: model list unavailable (%s)", type(exc).__name__)
        return {}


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
            and not standard_model.is_unchosen(name)
            and path_of(name, cache=cache) == "local"
            and _enabled(name, user_id)
        )

    for name in configured_list("chat_local"):
        if usable(name):
            return config.canonical_model_name(name)
    default = _household_default()
    if usable(default):
        return default
    for name, cfg in _all_models().items():
        if not standard_model.is_retired(cfg) and usable(name):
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
    for name in (*configured_list("chat_cloud"), *_all_models()):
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
# No local model
# ---------------------------------------------------------------------------


def local_ai_absent() -> bool:
    """True only when it is certain that there is no model here for Auto.

    The stored choice says there is no standard, Ollama answers now with no chat model
    Auto could use, and none is expected: no other Ollama entry in ``models.yaml``, no
    download still missing, no household default that can't be seen. Anything else (a
    failed store, Ollama away, a model that a failed listing hid) is ``False``.
    """
    from services.default_model import read_stored_default
    from services.default_model import same_tag
    from services.task_models import is_house_address

    if not standard_model.known_absent():
        return False
    try:
        installed = ollama_client.installed_models()
        listed = config._dynamic_ollama_models(installed)
        if any(
            not standard_model.is_retired(cfg)
            and not config.is_ollama_online(cfg)
            and is_house_address(cfg.get("base_url"))
            for cfg in listed.values()
        ):
            return False
        models = config._load_models_yaml()
        # An operator's entry may only fail to resolve now.
        if any(
            name != standard_model.GEMMA
            and config.is_ollama_config(cfg)
            and not standard_model.is_retired(cfg)
            and not config.is_ollama_online(cfg)
            for name, cfg in models.items()
        ):
            return False
        tags = [str(m.get("name") or "").lower() for m in installed]
        for role, wanted in config.get_ollama_startup_models():
            wanted = wanted.lower()
            if role != "chat" or same_tag(wanted, standard_model.RETIRED_TAG):
                continue
            if not any(same_tag(wanted, tag) for tag in tags):
                return False
        default = read_stored_default()
        if not default or default == AUTO_MODEL_ID or default in standard_model.FORMER_NAMES:
            return True
        return (
            default in models
            or default in listed
            or config.listed_model_name(default) in models
            or config.is_ollama_online({"model": default})
        )
    except Exception as exc:  # noqa: BLE001 - unknown: nothing goes online
        _log.warning("routing: local models unknown (%s)", type(exc).__name__)
        return False


def refused_model_name(name: str) -> bool:
    """A named model no chat runs: nobody knows it, or the unchosen standard Gemma.

    "Nobody knows" needs Ollama's answer. While it is away a pulled model cannot be told
    from a wrong name, so the name takes the usual path, which never sends it online.
    """
    if name == AUTO_MODEL_ID:
        return False
    try:
        config.get_model_config(name)
    except config.UnknownModelError:
        try:
            listed = config._dynamic_ollama_models(ollama_client.installed_models())
        except Exception:  # noqa: BLE001 - Ollama away
            return False
        known = config._load_models_yaml()
        return name not in listed and config.listed_model_name(name) not in known
    # After the lookup: it lists Ollama's models, which gives Gemma its old names.
    return standard_model.is_unchosen(name)


def has_chat_model(local: str | None, usable: Iterable[dict], cleaned: list[str]) -> bool:
    """Has the member a chat model? ``usable`` holds the configs of those they can pick,
    ``cleaned`` those only asked with a preview. A leftover of the small model is none."""
    return (
        local is not None
        or bool(cleaned)
        or any(not standard_model.is_retired(cfg) for cfg in usable)
    )


def answered_here(user_id: str, conversation_id: str) -> bool:
    """True when a model on this computer wrote an answer in this saved chat.

    Under Core's name that is one with a card, or one saved with ``HOME_MODEL_STEP``."""
    from services.conversations import HOME_MODEL_STEP

    try:
        row = _store().fetch_one(
            # SCOPE-EXEMPT: owner-keyed read of the caller's own answers' route.
            "SELECT 1 AS here FROM web_messages "
            "WHERE user_id = %s AND conversation_id = %s::uuid AND role = 'assistant' "
            "AND route_path = 'local' AND (model IS DISTINCT FROM %s OR steps @> %s::jsonb "
            "OR proposal IS NOT NULL) LIMIT 1",
            (user_id, conversation_id, CORE_MODEL, json.dumps([HOME_MODEL_STEP])),
        )
    except Exception as exc:  # noqa: BLE001 - fail closed: kept local
        _log.warning("routing: chat lookup failed (%s)", type(exc).__name__)
        return True
    return row is not None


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
    conversation_id: str | None = None,
    history_seeded: bool = False,
    history_from_home: bool = False,
    stay_home: bool = False,
) -> Candidate:
    """Pick the candidate before the context is gathered (rules 0, 1, 3 and 4).

    "Too long" compares the history's estimated tokens with the local model's plain-turn
    history share (:func:`services.context_budget.history_budget`), the same number the
    context builder trims to. Raises :class:`NoLocalModel` when Auto needs a local model
    and there is none.

    Without a local model (rule 6) Auto may go online. ``conversation_id`` is the saved
    chat (``None``: unsaved), ``history_seeded`` that its history holds a summary of
    another chat, ``history_from_home`` the client's word that an unsaved chat holds an
    answer written here, ``stay_home`` that the member pressed "Answer at home": never
    online then, however long the history, whatever model is named and whatever
    ``route_hint`` says. Also raises :class:`KeptLocalNeedsModel` and
    :class:`LocalAiUnreachable`.
    """
    from services.privacy_mode import blocks_remote_models

    if requested != AUTO_MODEL_ID:
        path = path_of(requested, cache=cache)
        # An online model picked by name gives way to "Answer at home": answered as Auto.
        if not (stay_home and path == "cloud"):
            return Candidate(
                requested=requested,
                auto=False,
                model=requested,
                path=path,
                reasons=("named_model",),
                member_choice=path == "cloud",
                stay_home=stay_home,
            )

    def local(*reasons: str) -> Candidate:
        return Candidate(
            requested=requested,
            auto=True,
            model=_local_or_raise(user_id, cache),
            path="local",
            reasons=reasons,
            member_choice=False,
            stay_home=stay_home,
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
    if stay_home:  # before every way online, "Ask online" included
        return local("local_first")
    local_model = resolve_chat_local(user_id, cache=cache)
    if local_model is None:
        # The order of these checks matters: each one is a reason to send nothing.
        online = resolve_chat_cloud(user_id, cache=cache)
        if online is None:
            raise NoLocalModel()
        if route_hint == "cloud":  # "Ask online" is the member's own choice
            return cloud(online, "ask_online", member_choice=True)
        if not local_ai_absent():
            raise LocalAiUnreachable()
        if history_seeded or (
            history_from_home
            if conversation_id is None
            else history_class in KEPT_LOCAL_UNDER_AUTO or answered_here(user_id, conversation_id)
        ):
            raise KeptLocalNeedsModel()
        return replace(cloud(online, "no_local_model", member_choice=False), no_local=True)
    if route_hint == "cloud":
        online = resolve_chat_cloud(user_id, cache=cache)
        if online is None:
            return local("no_cloud_model")
        return cloud(online, "ask_online", member_choice=True)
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
        kept_local_seen=first is not None or candidate.stay_home,
        no_local=candidate.no_local,
    )
    if candidate.no_local and first:  # nowhere to switch to
        raise KeptLocalNeedsModel()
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

    def __init__(self, *, withhold: bool, no_local: bool = False) -> None:
        self.withhold = withhold
        # Auto is online for want of a local model: a withheld result never reached one,
        # so it does not mark the chat, or its second question would always be refused.
        self.no_local = no_local
        self.seen_kept_local = False

    @classmethod
    def for_decision(cls, decision: RouteDecision) -> "ToolRouteGuard":
        return cls(
            withhold=decision.auto and not decision.member_choice and decision.path == "cloud",
            no_local=decision.no_local,
        )

    def _saw_kept_local(self) -> None:
        if not (self.no_local and self.withhold):
            self.seen_kept_local = True

    def apply(self, tool_name: str, raw: str, *, user_id: str) -> str:
        if tool_name == "search_files":
            return self._search_files(raw, user_id=user_id)
        if tool_name == "read_file":
            return self._read_file(raw, user_id=user_id) if self.no_local else raw
        label = _BUILTIN_TOOL_LABELS.get(tool_name) or DataClass.unlabelled
        if label in KEPT_LOCAL_UNDER_AUTO:
            self._saw_kept_local()
            if self.withhold:
                return json.dumps({"withheld": _WITHHELD})
        return raw

    def _read_file(self, raw: str, *, user_id: str) -> str:
        withheld = json.dumps({"withheld": _WITHHELD})
        try:
            body = json.loads(raw)
        except (TypeError, ValueError):
            return withheld
        if not isinstance(body, dict):
            return withheld
        if "error" in body:
            return raw
        path = body.get("path")
        if not isinstance(path, str) or not path:
            return withheld
        try:
            resolved = str(FilePath(path).resolve())  # as ``read_file`` reads it
            # Both: a ``..`` or a link hides the file, resolving hides an email scheme.
            labels = classify_paths([path, resolved], user_id=user_id)
        except (OSError, ValueError, RuntimeError):
            return withheld
        if any(
            labels.get(p, DataClass.unlabelled) in KEPT_LOCAL_UNDER_AUTO for p in (path, resolved)
        ):
            return withheld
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
                self._saw_kept_local()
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
