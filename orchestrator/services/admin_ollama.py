# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared Ollama admin operations for legacy `/settings/ollama-*` and v1 routes (LUM-451)."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any
from typing import Literal

import ollama_client
from fastapi import HTTPException
from models.api_v1 import StandardModelStatus
from ollama_client import _prettify_name
from services.ollama_pull_jobs import finalize_ollama_pull

import config
from services import cleaned_question
from services import default_model as default_model_svc
from services import routing
from services import standard_model

_log = logging.getLogger(__name__)

ModelFit = Literal["fits", "tight", "too_big"]

# LUM-1061 (P5): the fit rule, calibrated to LUM-1008's measured load figures
# (default-model benchmark, quickstart "Pull the default
# Ollama model"): at context 8192 Ollama needs 2.7 GiB to load llama3.2:3b (2.0 GB
# file) and 5.3 GiB for llama3.1:8b (4.9 GB file), and refuses the 8B outright on an
# 8 GB machine. Memory needed ~= file size + 1 GiB (context and runtime); the model's
# budget is total memory - 4 GiB (the rest of Lumogis and the system).
#
# The total is **this computer's** memory (``graph_status.total_memory_bytes``, Core's
# host). A household whose Ollama runs on another computer gets badges for the wrong
# machine, and GPU memory is not counted (Later in LUM-878, moved from LUM-1061:
# GPU memory in the fit badge).
CONTEXT_OVERHEAD_BYTES = 1 << 30
LUMOGIS_RESERVE_BYTES = 4 << 30
FITS_SHARE = 0.8


def memory_needed(size_bytes: int | None) -> int | None:
    """About how much memory loading a model of this file size needs, or ``None``."""
    if size_bytes is None or isinstance(size_bytes, bool) or size_bytes <= 0:
        return None
    return int(size_bytes) + CONTEXT_OVERHEAD_BYTES


def model_fit(needed: int | None, total: int | None) -> ModelFit | None:
    """``fits`` / ``tight`` / ``too_big`` for this machine, or ``None`` when unknown."""
    if needed is None or total is None:
        return None
    budget = total - LUMOGIS_RESERVE_BYTES
    if budget <= 0 or needed > budget:
        return "too_big"
    if needed <= FITS_SHARE * budget:
        return "fits"
    return "tight"


def friendly_model_name(tag: str) -> str:
    """One name for an Ollama model tag: ``"llama3.2:3b"`` -> ``"Llama 3.2 · 3B"``.

    Used for local rows, suggestions and ``GET /api/v1/models`` labels of unlabelled
    Ollama models, so the chat picker and Settings say the same thing.
    """
    base, _, variant = (tag or "").partition(":")
    if not base:
        return "Unknown model"
    name = _prettify_name(base)
    if variant and variant != "latest":
        name = f"{name} · {variant.upper()}"
    return name


@dataclass(frozen=True)
class SuggestedModel:
    name: str
    size_bytes: int
    description: str


# LUM-1061 (P4): the "Add a model" list. Facts only, no "recommended". Sizes are the
# Ollama library's download sizes for these tags.
SUGGESTED_MODELS: tuple[SuggestedModel, ...] = (
    SuggestedModel(
        "gemma4:12b-it-qat",
        7_200_000_000,
        "The standard model. Needs 32 GB of memory and an NVIDIA graphics card with at "
        "least 8 GB; 12 GB is better.",
    ),
    SuggestedModel(
        "qwen3:4b",
        2_500_000_000,
        "A little larger, and at home in many languages.",
    ),
    SuggestedModel(
        "gemma3:4b",
        3_300_000_000,
        "Can also look at photos you add to a chat.",
    ),
    SuggestedModel(
        "llama3.1:8b",
        4_900_000_000,
        "Larger and slower; best on a computer with 16 GB of memory.",
    ),
)


def _installed(tag: str | None) -> bool | None:
    """Whether Ollama has ``tag``; ``None`` when it does not answer."""
    if tag is None:
        return False
    try:
        return ollama_client.model_present(tag)
    except Exception:  # noqa: BLE001 - the page shows "unknown"
        return None


def _model_label(cfg: dict) -> str:
    return cfg.get("label") or friendly_model_name(cfg.get("model", ""))


def _usable_by(name: str, user_id: str | None) -> bool:
    if user_id is None:
        return default_model_svc._safe_is_enabled(name)
    try:
        return config.is_model_enabled(name, user_id=user_id)
    except Exception:  # noqa: BLE001
        return False


def build_standard_status(
    all_models: dict | None = None, *, user_id: str | None = None
) -> StandardModelStatus:
    """The standard model block of the AI models page, as ``user_id`` (the admin) sees it."""
    if all_models is None:
        all_models = config.get_all_models_config()
    current = standard_model.current()
    choice = standard_model.choice()
    check = standard_model.computer_check()
    # From models.yaml: the page offers it also while it is not the standard.
    gemma_tag = config._load_models_yaml().get(standard_model.GEMMA, {}).get("model")

    gemma_installed = _installed(gemma_tag)
    reachable = gemma_installed is not None

    on_card = None
    if reachable and check.graphics_card and gemma_tag:
        on_card = ollama_client.loaded_vram_bytes(gemma_tag)

    chat_default_label = None
    default = default_model_svc.household_default_model(all_models, fallback=False)
    if default in all_models and default != current and config.is_local_config(all_models[default]):
        chat_default_label = _model_label(all_models[default])

    local = chat_local_label = None
    if current is None:
        local = routing.resolve_chat_local(user_id or "default", cache={})
        if local is not None:
            chat_local_label = _model_label(all_models.get(local, {}))

    has_model = routing.has_chat_model(
        local,
        [cfg for name, cfg in all_models.items() if _usable_by(name, user_id)],
        cleaned_question.online_models(user_id) if user_id else [],
    )

    return StandardModelStatus(
        model_id=current,
        label=_model_label(all_models.get(current, {})) if current else None,
        source=choice.source if choice else None,
        reason=choice.reason if choice else None,
        notice=standard_model.notice(is_admin=True, has_model=has_model),
        check_reason=check.reason,
        memory_bytes=check.memory_bytes,
        on_card_bytes=on_card,
        card_too_small=on_card is not None and on_card < standard_model.MIN_ON_CARD_BYTES,
        gemma_installed=gemma_installed,
        chat_default_label=chat_default_label,
        chat_local_label=chat_local_label,
    )


def validate_model_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or not re.match(r"^[a-zA-Z0-9_\-.:]+$", cleaned):
        raise HTTPException(status_code=400, detail="Invalid model name.")
    return cleaned


def build_ollama_discovery(user_id: str | None = None) -> dict[str, Any]:
    """Return local Ollama models and the public catalog for admin UIs."""
    local = ollama_client.list_local_models()
    catalog = ollama_client.fetch_catalog()
    local_names = {m.get("name", "").split(":")[0] for m in local}
    for entry in catalog:
        entry["installed"] = entry["name"].split(":")[0] in local_names
        entry["display_name"] = _prettify_name(entry["name"])

    from services import graph_status

    total = graph_status.total_memory_bytes()
    local_tags: set[str] = set()
    for m in local:
        tag = m.get("name") or ""
        local_tags.add(tag)
        m["display_name"] = friendly_model_name(tag)
        needed = memory_needed(m.get("size"))
        m["memory_needed_bytes"] = needed
        m["fit"] = model_fit(needed, total)

    suggestions = []
    for s in SUGGESTED_MODELS:
        needed = memory_needed(s.size_bytes)
        suggestions.append(
            {
                "name": s.name,
                "display_name": friendly_model_name(s.name),
                "description": s.description,
                "size_bytes": s.size_bytes,
                "memory_needed_bytes": needed,
                "fit": model_fit(needed, total),
                # Exact tag: llama3.2:1b does not make llama3.2:3b "installed".
                "installed": s.name in local_tags,
            }
        )

    all_models = config.get_all_models_config()
    alias_map: dict[str, str] = {}
    for alias, cfg in all_models.items():
        ollama_model = cfg.get("model", "")
        if config.is_ollama_config(cfg):
            alias_map[ollama_model] = alias
    # Always named, so Download, Use and Delete work while it is not the standard.
    gemma_tag = config._load_models_yaml().get(standard_model.GEMMA, {}).get("model")
    if gemma_tag:
        alias_map[gemma_tag] = standard_model.GEMMA

    default_model = default_model_svc.household_default_model(all_models)
    embedding_model = os.environ.get("EMBEDDING_MODEL", "nomic-embed-text")

    return {
        "local": local,
        "catalog": catalog,
        "alias_map": alias_map,
        "embedding_model": embedding_model,
        "default_model": default_model,
        "machine_memory_bytes": total,
        "suggestions": suggestions,
        # The legacy route returns this dict as it is, so it matches v1's without nulls.
        "standard": build_standard_status(all_models, user_id=user_id).model_dump(
            exclude_none=True
        ),
    }


def sync_pull_model(name: str, app_state: Any) -> dict[str, Any]:
    """Blocking pull for legacy HTML dashboard (`POST /settings/ollama-pull`)."""
    validated = validate_model_name(name)
    try:
        ollama_client.pull_model(validated)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Ollama pull failed: {exc}") from exc

    qdrant_init_warning = finalize_ollama_pull(validated, app_state)
    return {
        "status": "pulled",
        "name": validated,
        "qdrant_init_warning": qdrant_init_warning,
    }


def delete_model(name: str, *, actor_user_id: str = "default") -> dict[str, str]:
    """Remove a locally pulled Ollama model and refresh LibreChat config.

    When the household default names this model it is cleared (and audited), so new
    chats never start on a model that is gone (LUM-1061). The home's standard model is
    refused: background work would keep asking for a model that is gone (LUM-1085).
    """
    validated = validate_model_name(name)
    if standard_model.is_standard_tag(validated):
        raise HTTPException(status_code=409, detail="standard_model")
    # Before the delete: a dynamic alias leaves the model list with its model.
    try:
        default_hit = default_model_svc.stored_default_names_ollama_model(validated)
    except Exception:
        default_hit = None
    try:
        ollama_client.delete_model(validated)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Ollama delete failed: {exc}") from exc

    if default_hit:
        try:
            default_model_svc.clear_household_default(
                actor_user_id=actor_user_id, previous=default_hit, reason="model_removed"
            )
        except Exception as exc:  # noqa: BLE001 - the model is already gone; say so, do not 502
            _log.warning(
                "admin_ollama: could not clear the household default — %s", type(exc).__name__
            )

    # Lazy import avoids routes.admin ↔ services.admin_ollama cycle at import time.
    from routes.admin import _sync_librechat_config

    _sync_librechat_config()
    return {"status": "deleted", "name": validated}
