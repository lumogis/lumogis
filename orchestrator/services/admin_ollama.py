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
from ollama_client import _prettify_name
from services.ollama_pull_jobs import finalize_ollama_pull

import config
from services import default_model as default_model_svc

_log = logging.getLogger(__name__)

ModelFit = Literal["fits", "tight", "too_big"]

# LUM-1061 (P5): the fit rule, calibrated to LUM-1008's measured load figures
# (docs/private/benchmarks/lum-1008-default-model.md, quickstart "Pull the default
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
        "llama3.2:3b",
        2_000_000_000,
        "Small and quick. New installs start with this one.",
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


def validate_model_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or not re.match(r"^[a-zA-Z0-9_\-.:]+$", cleaned):
        raise HTTPException(status_code=400, detail="Invalid model name.")
    return cleaned


def build_ollama_discovery() -> dict[str, Any]:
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
    chats never start on a model that is gone (LUM-1061).
    """
    validated = validate_model_name(name)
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
