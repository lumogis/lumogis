# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""
Wiring layer: reads .env, returns cached adapter singletons.

Every get_*() call returns the same object after first construction.
Call shutdown() during app teardown to close connections.
"""

import contextlib
import contextvars
import ipaddress
import json
import logging
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Literal
from urllib.parse import urlparse
from urllib.parse import urlunparse

import compose_ingest_binds
import yaml
from ports.embedder import Embedder
from ports.llm_provider import LLMProvider
from ports.metadata_store import MetadataStore
from ports.vector_store import VectorStore

from services import host_env

if TYPE_CHECKING:  # annotations only — config must not import models.api_v1 at runtime
    from models.api_v1 import ModelDisabledReason
    from models.ingest import DocElement
    from models.ingest import ExtractResult
    from services.llm_connector_map import CredentialSnapshot
    from services.online_call_lock import ApprovedText

_log = logging.getLogger(__name__)
_instances: dict[str, object] = {}
_effective_graph_mode: str | None = None
_graph_store_import_warning_emitted: bool = False
_falkordb_legacy_graph_name_warned: bool = False
_memories_qdrant_indexes_ensured: bool = False
_models_config: dict | None = None
_tasks_config: dict | None = None  # LUM-877: the ``tasks:`` block of models.yaml

# ---------------------------------------------------------------------------
# kg_settings TTL cache (hot-reload KG parameters)
# ---------------------------------------------------------------------------

_settings_cache: dict[str, str] = {}
_settings_cache_loaded_at: float = 0.0
_settings_cache_lock = threading.Lock()
_SETTINGS_TTL = 30.0  # seconds


def _get_setting(key: str, default: str) -> str:
    """Read a setting from kg_settings table (TTL-cached, 30 s).

    Falls back to *default* if the key is not in the DB or if Postgres is
    unavailable.  Never raises.  Internal use only — callers are the typed
    getter functions below.
    """
    global _settings_cache, _settings_cache_loaded_at

    now = time.monotonic()
    with _settings_cache_lock:
        if now - _settings_cache_loaded_at < _SETTINGS_TTL:
            return _settings_cache.get(key, default)

    # Cache expired — re-fetch outside the lock to avoid blocking callers
    # during a slow DB query.  A double-fetch on cache expiry is acceptable.
    try:
        ms = get_metadata_store()
        rows = ms.fetch_all("SELECT key, value FROM kg_settings")
        new_cache = {r["key"]: r["value"] for r in rows}
        with _settings_cache_lock:
            _settings_cache = new_cache
            _settings_cache_loaded_at = time.monotonic()
        return new_cache.get(key, default)
    except Exception:
        _log.warning(
            "kg_settings: failed to read from Postgres — using env/default fallback for key=%r",
            key,
        )
        return default


def invalidate_settings_cache() -> None:
    """Force the next _get_setting call to re-fetch from Postgres.

    Called by POST /kg/settings after a successful write so the new value
    is visible on the very next request.
    """
    global _settings_cache_loaded_at
    with _settings_cache_lock:
        _settings_cache_loaded_at = 0.0


# ---------------------------------------------------------------------------
# Stop entity list cache (mtime-based invalidation)
# ---------------------------------------------------------------------------

_stop_entity_set: set[str] = set()
# (path, mtime) of the file the cached set was read from: the effective file can
# switch from the shipped list to the persisted one, and their mtimes may collide.
_stop_entity_mtime: tuple[str, float] | None = None

_STOP_ENTITIES_FILE = "stop_entities.txt"


def get_stop_entities_path() -> str:
    """Where the admin's stop-entities list lives, and where edits are written.

    ``STOP_ENTITIES_PATH`` when set, else ``{WORKSPACE_PATH}/config/stop_entities.txt``
    (LUM-922). It used to be ``/app/config/stop_entities.txt``, inside the image:
    edits lived in the container's writable layer, every recreate lost them and
    the DR backup never saw them. The workspace is a host bind mount that the DR
    backup copies. Does not check whether the file exists.
    """
    explicit = os.environ.get("STOP_ENTITIES_PATH", "").strip()
    if explicit:
        return explicit
    return str(get_workspace_path() / "config" / _STOP_ENTITIES_FILE)


def get_stop_entities_seed_path() -> str:
    """The list shipped with Lumogis, which is also the pre-LUM-922 location.

    ``STOP_ENTITIES_SEED_PATH`` when set, else ``/app/config/stop_entities.txt``
    (then the image-baked ``/opt/lumogis/config``). Read-only: never written.
    """
    explicit = os.environ.get("STOP_ENTITIES_SEED_PATH", "").strip()
    if explicit:
        return explicit
    return _resolve_config_file(_STOP_ENTITIES_FILE)


def get_stop_entities_read_path() -> str:
    """The file the stop list is read from: the persisted list, else the shipped one.

    Until the persisted file exists (first boot, or a workspace that is not
    writable) the shipped list applies, exactly as before LUM-922; it never
    silently becomes empty.
    """
    path = get_stop_entities_path()
    if os.path.isfile(path):
        return path
    seed = get_stop_entities_seed_path()
    if os.path.isfile(seed):
        return seed
    return path


def ensure_stop_entities_file() -> bool:
    """One-time migration (LUM-922): copy the old/shipped list to the persisted path.

    Copies only when the persisted file is missing, so a list the admin has
    edited is never overwritten. The copy is written to a temp file and linked
    into place, which fails if the target appeared meanwhile. Returns True when
    a copy was made. Never raises: on failure the shipped list keeps applying
    (see :func:`get_stop_entities_read_path`).
    """
    import shutil
    import tempfile

    dest = Path(get_stop_entities_path())
    seed = Path(get_stop_entities_seed_path())
    if dest.exists() or dest.is_symlink():
        return False
    try:
        if not seed.is_file() or seed.resolve() == dest.resolve(strict=False):
            return False
    except OSError:
        return False
    tmp: str | None = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Not services/_atomic_file.atomic_write_text (LUM-331): this copy must
        # never clobber an existing file, so it links instead of replacing.
        fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".stop_entities_", suffix=".tmp")
        os.close(fd)
        shutil.copyfile(seed, tmp)
        os.chmod(tmp, 0o644)
        try:
            os.link(tmp, dest)
        except FileExistsError:
            return False
        except OSError:
            # A filesystem without hard links: rename, after one more check.
            if dest.exists():
                return False
            os.replace(tmp, dest)
            tmp = None
        _log.info("Stop entity list copied from %s to %s (LUM-922)", seed, dest)
        return True
    except OSError as exc:
        _log.warning(
            "Could not create the stop entity list at %s (%s); the shipped list at %s "
            "applies and admin edits will fail until the folder is writable",
            dest,
            exc,
            seed,
        )
        return False
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


# Provider → installation-wide BYO OAuth client-id env var (LUM-686 / 674a).
# Device-flow public clients need no secret; a later confidential-client path
# would add its own var. 674a wires the credential/transport path; the connect
# flow (device authorization grant) is 674b.
_OAUTH_CLIENT_ID_ENV: dict[str, str] = {
    "google": "LUMOGIS_OAUTH_GOOGLE_CLIENT_ID",
    "microsoft": "LUMOGIS_OAUTH_MICROSOFT_CLIENT_ID",
}


def oauth_client_id(provider: str) -> str | None:
    """The operator's BYO OAuth ``client_id`` for ``provider`` (Gmail/Outlook),
    read from the installation-wide env var, or ``None`` when unset/empty.

    Read by :func:`services.email_oauth._client_id`. Unknown provider → ``None``.
    """
    env_name = _OAUTH_CLIENT_ID_ENV.get(provider)
    if not env_name:
        return None
    value = (os.environ.get(env_name) or "").strip()
    return value or None


def get_stop_entity_set() -> set[str]:
    """Return a cached set of lowercased stop phrases from stop_entities.txt.

    Reads :func:`get_stop_entities_read_path` (the persisted list, else the
    shipped one). The file is re-read only when it or its mtime changes. On
    missing/unreadable file: logs a WARNING once and returns an empty set.
    Never raises.
    """
    global _stop_entity_set, _stop_entity_mtime

    path_str = get_stop_entities_read_path()
    try:
        mtime = (path_str, os.path.getmtime(path_str))
    except OSError:
        if _stop_entity_mtime is not None:
            # Previously loaded; file disappeared — keep the cached set.
            return _stop_entity_set
        _log.warning(
            "Stop entity list not found or unreadable at %r — using empty stop set",
            path_str,
        )
        return _stop_entity_set

    if mtime == _stop_entity_mtime:
        return _stop_entity_set

    try:
        phrases: set[str] = set()
        with open(path_str, encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    phrases.add(stripped.lower())
        _stop_entity_set = phrases
        _stop_entity_mtime = mtime
        _log.info("Stop entity list loaded: %d phrases from %r", len(phrases), path_str)
    except Exception:
        _log.warning(
            "Failed to read stop entity list from %r — using previous set (%d phrases)",
            path_str,
            len(_stop_entity_set),
            exc_info=True,
        )

    return _stop_entity_set


def _resolve_config_file(name: str) -> str:
    """Return a readable file path for a config file.

    Tries the bind-mounted location (/app/config/) first, then the
    image-baked fallback (/opt/lumogis/config/).  Docker bind mounts
    can create empty directories instead of files on some host
    configurations, so we verify the path is a regular file.
    """
    candidates = [
        Path(__file__).resolve().parent / "config" / name,  # /app/config/<name>
        Path("/opt/lumogis/config") / name,  # baked into image
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return str(candidates[0])


def _models_yaml_path() -> str:
    """Path of config/models.yaml (``MODELS_CONFIG`` overrides); one copy for both loaders."""
    return os.environ.get("MODELS_CONFIG", _resolve_config_file("models.yaml"))


def _load_models_yaml() -> dict:
    """Load and cache config/models.yaml."""
    global _models_config
    if _models_config is None:
        config_path = _models_yaml_path()
        with open(config_path) as f:
            models = yaml.safe_load(f).get("models", {})
        # The bundled Ollama address follows OLLAMA_URL; any other stays as written.
        for entry in models.values():
            if str(entry.get("base_url", "")).rstrip("/") == "http://ollama:11434/v1":
                entry["base_url"] = _OLLAMA_BASE_URL
        _models_config = models
    return _models_config


def _read_tasks_raw():
    """Return the raw ``tasks:`` value of config/models.yaml (any type, or ``None``)."""
    with open(_models_yaml_path()) as f:
        return (yaml.safe_load(f) or {}).get("tasks")


def _load_tasks_yaml() -> dict:
    """Load and cache the ``tasks:`` block of config/models.yaml (LUM-877).

    Same path as :func:`_load_models_yaml` (:func:`_models_yaml_path`). Caches ``{}`` when the
    block is absent or not a mapping (``services.task_models.check_tasks_at_boot``
    reads the raw value itself to warn). The guard is ``is None``, never a falsy
    test, so an empty table is not re-read on every call.
    """
    global _tasks_config
    if _tasks_config is None:
        tasks = _read_tasks_raw() or {}
        _tasks_config = tasks if isinstance(tasks, dict) else {}
    return _tasks_config


_OLLAMA_BASE_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/") + "/v1"

# LUM-974: Ollama's /v1 API ignores a per-request context size, so the size is set on the
# ``ollama`` service (compose ``OLLAMA_CONTEXT_LENGTH``, default 8192). Core reads the same
# variable as the ceiling for every Ollama model's planning budget.
_OLLAMA_CONTEXT_DEFAULT = 8192
# Ollama ignores an unparseable value and runs at its own default, 4096 on every box below
# 24 GiB of VRAM. Planning more than that would break "the ceiling never exceeds what runs".
_OLLAMA_CONTEXT_UNPARSEABLE = 4096
# Core plans in estimated tokens (chars/4); Ollama counts real ones. LUM-974 Pass 0 step 3
# (2026-11-23, llama3.2 tokenizer, Ollama 0.20.3): estimate / real = 0.872 on an English
# household chat and 0.8499 on a German one, so r = 0.8499 < 0.85 -> plan within 0.75 of the
# context. Only a real tokenizer would remove the gap.
_OLLAMA_PLANNING_FACTOR: float = 0.75
_ollama_context_warned: set[tuple[str, str]] = set()


def get_ollama_context_length() -> int:
    """Context length (tokens) Ollama runs every model with: ``OLLAMA_CONTEXT_LENGTH``.

    Unset or blank -> 8192. A positive integer -> that value (a warning below 2048, never
    clamped up: Core would then plan more than Ollama runs). Anything else -> 4096, what
    Ollama itself falls back to. Both warnings are logged once per distinct raw value
    (this runs on every chat turn).
    """
    raw = os.environ.get("OLLAMA_CONTEXT_LENGTH")
    if raw is None or not raw.strip():
        return _OLLAMA_CONTEXT_DEFAULT
    text = raw.strip()
    shown = text if len(text) <= 32 else text[:32] + "..."
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value <= 0:
        if ("invalid", text) not in _ollama_context_warned:
            _ollama_context_warned.add(("invalid", text))
            _log.warning(
                "ollama_context_length_invalid: OLLAMA_CONTEXT_LENGTH=%r is not a positive "
                "whole number; Ollama ignores it and runs at its default, so Core assumes "
                "a context of %d",
                shown,
                _OLLAMA_CONTEXT_UNPARSEABLE,
            )
        return _OLLAMA_CONTEXT_UNPARSEABLE
    if value < 2048 and ("small", text) not in _ollama_context_warned:
        _ollama_context_warned.add(("small", text))
        _log.warning(
            "ollama_context_length_small: OLLAMA_CONTEXT_LENGTH=%d is below 2048; local "
            "models will have very little room for a chat",
            value,
        )
    return value


def get_ollama_planning_ceiling() -> int:
    """The most Core plans into one Ollama prompt: the context length times the factor."""
    return int(get_ollama_context_length() * _OLLAMA_PLANNING_FACTOR)


def _url_host_port(url: str) -> tuple[str, int | None] | None:
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url if "://" in url else f"http://{url}")
        host = (parts.hostname or "").lower()
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return None
    return (host, port) if host else None


def _is_configured_ollama_url(base_url: str) -> bool:
    """True if ``base_url`` points at the same host and port as ``OLLAMA_URL``.

    LUM-1036: on a host install ``OLLAMA_URL`` is an IP or ``host.docker.internal``,
    which has no "ollama" in it. Only the operator-set Ollama address counts, never an
    arbitrary ``base_url``.
    """
    target = _url_host_port(base_url)
    ollama = _url_host_port(os.environ.get("OLLAMA_URL", "http://ollama:11434"))
    return target is not None and target == ollama


def is_ollama_config(cfg: dict) -> bool:
    """True for a model config that runs on Ollama.

    By URL ("ollama" in it, or the same host and port as ``OLLAMA_URL``), or found by
    asking Ollama (``dynamic_ollama``).
    """
    if cfg.get("dynamic_ollama"):
        return True
    base = (cfg.get("base_url") or "").strip().lower()
    if not base:
        return False
    return "ollama" in base or _is_configured_ollama_url(base)


def is_ollama_online(cfg: dict) -> bool:
    """True when Ollama answers with its online service instead of this computer.

    Ollama marks such a model with the tag ``cloud`` or ``…-cloud`` and lists it with a
    ``remote_host``; ``ollama.com`` is that service itself.
    """
    if cfg.get("ollama_remote"):
        return True
    tag = str(cfg.get("model") or "").lower().rpartition(":")[2]
    if tag == "cloud" or tag.endswith("-cloud"):
        return True
    host = (urlparse(str(cfg.get("base_url") or "").strip().lower()).hostname or "").rstrip(".")
    return host == "ollama.com" or host.endswith(".ollama.com")


def _is_at_home(cfg: dict) -> bool:
    """True when an Ollama entry's address leads to this household.

    Found by asking Ollama, at the ``OLLAMA_URL`` address, or a house address
    (``task_models.is_house_address``). An address that can't be looked up is not at home.
    """
    if cfg.get("dynamic_ollama"):
        return True
    base = (cfg.get("base_url") or "").strip()
    if _is_configured_ollama_url(base.lower()):
        return True
    from services.task_models import is_house_address

    try:
        return is_house_address(base)
    except Exception:  # the egress guard can refuse the lookup itself
        return False


def is_local_config(cfg: dict) -> bool:
    """True when the model of this config entry runs on this household's Ollama."""
    return is_ollama_config(cfg) and not is_ollama_online(cfg) and _is_at_home(cfg)


def is_ollama_outside_home(cfg: dict) -> bool:
    """True for an Ollama that counts as online only because of its address."""
    return is_ollama_config(cfg) and not is_ollama_online(cfg) and not _is_at_home(cfg)


def _warn_ollama_outside_home() -> None:
    """One line per models.yaml entry that an address keeps from counting as local."""
    for name, cfg in _load_models_yaml().items():
        if is_ollama_outside_home(cfg):
            _log.warning(
                "ollama_outside_home: model=%s counts as online because its Ollama address is "
                "not on the home network. If that computer is your own, set that address as "
                "OLLAMA_URL, or add its host to EMAIL_LLM_ALLOWLIST.",
                name,
            )


def log_ollama_context_length() -> None:
    """One boot line naming the context Ollama runs with and the one Core plans within."""
    _log.info(
        "ollama_context_length: Ollama runs local models with %d tokens and Core plans "
        "prompts within %d (OLLAMA_CONTEXT_LENGTH). The bundled ollama service uses the "
        "same value; an Ollama outside this compose file must set it too.",
        get_ollama_context_length(),
        get_ollama_planning_ceiling(),
    )


# The names the last Ollama listing would have given the standard Gemma tag had it not
# been a models.yaml entry: {old name: "gemma-standard"}. Saved defaults and chats hold them.
_old_model_names: dict[str, str] = {}


def _dynamic_ollama_models(listing: list[dict] | None = None) -> dict:
    """Return synthetic config entries for Ollama models not in models.yaml.

    Queries Ollama for installed models and creates entries for any that
    aren't already defined in the YAML. This lets users pull models via
    the dashboard and immediately use them in LibreChat.
    """
    local = listing
    if local is None:
        try:
            import ollama_client

            local = ollama_client.list_local_models()
        except Exception:
            return {}

    yaml_models = _load_models_yaml()
    yaml_ollama_names = set()
    for cfg in yaml_models.values():
        if is_ollama_config(cfg):
            yaml_ollama_names.add(cfg.get("model", ""))

    embedding_model = os.environ.get("EMBEDDING_MODEL", "nomic-embed-text")
    standard_tag = yaml_models.get("gemma-standard", {}).get("model")
    dynamic: dict = {}
    old_names: dict[str, str] = {}

    def _remote(m: dict) -> bool:
        return bool(m.get("remote_host") or m.get("remote_model"))

    def _rank(m: dict) -> int:
        if m.get("name") == standard_tag:
            return 1
        return 2 if is_ollama_online({"model": m.get("name"), "ollama_remote": _remote(m)}) else 0

    # A listing without the tag says nothing about it (a failed listing is empty too).
    listed_standard = next(
        (m for m in local if standard_tag and m.get("name") == standard_tag), None
    )
    if listed_standard is not None:
        if _remote(listed_standard):
            yaml_models["gemma-standard"]["ollama_remote"] = True
        else:
            yaml_models["gemma-standard"].pop("ollama_remote", None)

    # Within the standard's family: local models are named first, then the standard tag,
    # then online ones. So a plain ``gemma4`` never moves to an online model, and other
    # gemma4 models keep their names whether or not the standard is installed.
    ordered = list(local)
    if standard_tag:
        family = standard_tag.split(":")[0]
        slots = [i for i, m in enumerate(local) if m.get("name", "").split(":")[0] == family]
        for i, m in zip(slots, sorted((local[i] for i in slots), key=_rank)):
            ordered[i] = m
    for m in ordered:
        full_name = m.get("name", "")
        base_name = full_name.split(":")[0]
        is_standard_tag = bool(standard_tag) and full_name == standard_tag
        if not is_standard_tag and (
            full_name in yaml_ollama_names or base_name in yaml_ollama_names
        ):
            continue
        if base_name == embedding_model or full_name == embedding_model:
            continue
        alias = base_name
        if alias in yaml_models or alias in dynamic or alias in old_names:
            alias = full_name.replace(":", "-")
        if is_standard_tag:
            old_names[alias] = "gemma-standard"
            continue
        dynamic[alias] = {
            "adapter": "openai",
            "model": full_name,
            "base_url": _OLLAMA_BASE_URL,
            "tools": False,
            "dynamic_ollama": True,
            # LUM-974: pulled models run at the context Ollama is started with.
            "context_budget": get_ollama_context_length(),
        }
        if _remote(m):
            dynamic[alias]["ollama_remote"] = True
    global _old_model_names
    _old_model_names = old_names
    return dynamic


def get_all_models_config() -> dict:
    """Return models from YAML merged with dynamically pulled Ollama models.

    The bundled local model is listed only while it is this home's standard, so nothing
    takes it after an admin stops using it.
    """
    from services import standard_model

    merged = dict(_load_models_yaml())
    merged.update(_dynamic_ollama_models())
    if standard_model.current() is None:
        merged.pop(standard_model.GEMMA, None)
    return merged


def listed_model_name(name: str) -> str:
    """``name`` as the last Ollama listing would call it now. No I/O."""
    return _old_model_names.get(name, name)


def canonical_model_names(names) -> dict[str, str]:
    """``{old name: current name}`` for those of ``names`` that stand for the standard Gemma.

    One Ollama listing at most, and none unless a name outside models.yaml starts like
    the standard's tag.
    """
    yaml_models = _load_models_yaml()
    family = yaml_models.get("gemma-standard", {}).get("model", "").split(":")[0]
    if not family:
        return {}
    unknown = [n for n in names if n and n not in yaml_models and n.startswith(family)]
    if not unknown:
        return {}
    dynamic = _dynamic_ollama_models()
    return {n: _old_model_names[n] for n in unknown if n not in dynamic and n in _old_model_names}


def canonical_model_name(name: str) -> str:
    return canonical_model_names([name]).get(name, name)


def _is_marked(name: str, flag: str) -> bool:
    """True when the config entry of model ``name`` carries ``flag: true``."""
    try:
        return get_model_config(name).get(flag) is True
    except UnknownModelError:
        return False


def is_agent_tested(name: str) -> bool:
    """True when the model is marked good enough for multi-step tasks."""
    return _is_marked(name, "agent_tested")


def is_offer_tested(name: str) -> bool:
    """True when the model is marked good enough to read marketplace offers."""
    return _is_marked(name, "offers_tested")


def is_actions_tested(name: str) -> bool:
    """True when the model is marked good enough to prepare a reminder, list or note."""
    return _is_marked(name, "actions_tested")


def is_facts_tested(name: str) -> bool:
    """True when the model is marked good enough to notice facts in chats."""
    return _is_marked(name, "facts_tested")


def is_research_tested(name: str) -> bool:
    """True when the model is marked good enough for deep research."""
    return _is_marked(name, "research_tested")


def get_graphics_card() -> bool:
    """True when the graphics card compose file is on (it alone sets the variable)."""
    return os.environ.get("LUMOGIS_GRAPHICS_CARD", "").strip().lower() == "nvidia"


def is_bundled_ollama() -> bool:
    """True when ``OLLAMA_URL`` is the ``ollama`` service of this stack."""
    target = _url_host_port(os.environ.get("OLLAMA_URL", "http://ollama:11434"))
    return target is not None and target[0] == "ollama"


class UnknownModelError(ValueError):
    """``get_model_config`` was asked for a model that is not configured.

    A ``ValueError`` subclass so every existing ``except ValueError`` caller
    behaves as before; ``GET /api/v1/models`` catches only this subclass
    (LUM-881) so an unrelated ``ValueError`` still surfaces.
    """


def get_model_config(model_name: str) -> dict:
    """Return a single model's config entry (YAML or dynamic Ollama)."""
    models = _load_models_yaml()
    if model_name in models:
        return models[model_name]
    dynamic = _dynamic_ollama_models()
    if model_name in dynamic:
        return dynamic[model_name]
    listed = listed_model_name(model_name)
    if listed in models:
        return models[listed]
    raise UnknownModelError(f"Unknown model '{model_name}'. Available: {list(models.keys())}")


def model_accepts_images(name: str, cfg: dict | None = None) -> bool:
    """True when the model can be sent an image (LUM-1017). Never raises.

    1. ``models.yaml`` ``vision: true|false`` decides when present (no probe).
    2. Otherwise an Ollama model is asked once (cached): ``"vision"`` among the
       capabilities ``/api/show`` reports.
    3. Anything else is False. An unknown model is False.

    ``cfg`` is the model's config entry when the caller already holds it (``GET /models``
    does), which saves a second Ollama listing per model.
    """
    if cfg is None:
        try:
            cfg = get_model_config(name)
        except UnknownModelError:
            return False
    if "vision" in cfg:
        return bool(cfg["vision"])
    if is_ollama_config(cfg):
        import ollama_client

        return "vision" in ollama_client.show_capabilities(cfg.get("model") or name)
    return False


def _close_llm_provider_hierarchy(provider) -> None:
    """Best-effort close of httpx clients on cached LLM adapter stacks."""
    seen: set[int] = set()
    cur = provider
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        client = getattr(cur, "_client", None)
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    _log.debug("failed to close LLM HTTP client", exc_info=True)
        cur = getattr(cur, "_inner", None)


def invalidate_llm_cache() -> None:
    """Remove cached LLM provider instances (legacy and per-user keys).

    Targets ``llm_<model>`` (legacy underscore) and ``llm:…`` (current
    per-user / global cache keys from :func:`get_llm_provider`). HTTP
    clients are closed before eviction so httpx pools cannot outlive
    allowlist or credential changes.

    Under ``AUTH_ENABLED=true`` the connector change-listener typically
    calls :func:`invalidate_llm_cache_for_user`; admin settings flush
    may still invoke this helper in auth-off mode. Household and system
    ``llm_*`` key writes in :mod:`services.credential_tiers` call it too
    (LUM-928): a shared key sits in every user's cache slot.
    """
    to_drop = [k for k in _instances if k.startswith("llm_") or k.startswith("llm:")]
    for k in to_drop:
        _close_llm_provider_hierarchy(_instances[k])
        del _instances[k]
    if to_drop:
        _log.info("LLM cache invalidated: %s", to_drop)


def invalidate_llm_cache_for_user(user_id: str | None) -> None:
    """Drop per-user LLM adapters from the cache.

    The new cache key shape (set by :func:`get_llm_provider`) is
    ``"llm:<user_id or '_global'>:<model_name>"`` for cloud models
    and ``"llm:_local:<model_name>"`` for local models. Pass
    ``user_id`` to drop one user's cloud entries; pass ``None`` to
    drop the legacy/global slot only (auth-off mode).

    Local model entries are **never** evicted by this helper —
    they hold no per-user secret material. The change-listener
    registered at the bottom of this module funnels every
    credential mutation through here.
    """
    target = user_id if user_id else "_global"
    prefix = f"llm:{target}:"
    to_drop = [k for k in _instances if k.startswith(prefix)]
    for k in to_drop:
        _close_llm_provider_hierarchy(_instances[k])
        del _instances[k]
    if to_drop:
        _log.info("LLM cache invalidated (per-user=%s): %s", target, to_drop)


def is_local_model(model_name: str) -> bool:
    """True if the model runs locally on Ollama (see ``is_ollama_config``).

    A model that Ollama only passes on to its own online service is not local, although
    Core reaches it through the local Ollama (LUM-1125).

    Privacy mode, the egress guard and the model list all read this.
    """
    try:
        return is_local_config(get_model_config(model_name))
    except ValueError:
        return False


def is_model_enabled(
    model_name: str,
    *,
    user_id: str | None = None,
    _credentials_present: "CredentialSnapshot | None" = None,
    _privacy_blocks_remote: bool | None = None,
) -> bool:
    """True if the model is available for use.

    Plan ``llm_provider_keys_per_user_migration`` Pass 2.5: extended
    with ``user_id`` (per-user resolution under
    ``AUTH_ENABLED=true``) and ``_credentials_present`` (perf hint
    for ``/v1/models`` to avoid N point queries — single underscore
    prefix marks it as not-public and exempt from semver).

    Rules:

    - Unknown model (not in YAML): always False.
    - Models without ``api_key_env`` (local Ollama models): always
      enabled regardless of ``user_id``.
    - Optional models (``optional: true`` in YAML): require an
      explicit household toggle stored as ``app_setting`` key
      ``"optional_{model_name}" = "true"`` (kept as a household
      admin gate per question 10) in addition to a key. The
      household toggle is checked first under both auth modes; if
      off, the function returns False without consulting per-user
      rows / env.
    - Cloud models (``api_key_env`` set): enabled iff
      :func:`services.llm_connector_map.key_tier` returns a serving tier — the
      chat-time resolver's own walk (LUM-928): user → household → system → env,
      the env tier only under ``AUTH_ENABLED=false``, a switched-off user row
      stops the walk, and ``user_id is None`` skips the user tier (under
      ``AUTH_ENABLED=true`` a caller with no user is always off, because
      ``get_llm_provider`` refuses it). ``app_settings`` is not read. Never
      raises — admin/dashboard callers like ``_safe_is_enabled`` poll without
      a request user.

    The ``_credentials_present`` hint, when supplied, replaces the
    per-call record reads with a
    :class:`~services.llm_connector_map.CredentialSnapshot` lookup.
    Pass ``llm_connector_map.get_user_credentials_snapshot(user_id)``
    once per request and reuse for every model.
    """
    try:
        cfg = get_model_config(model_name)
    except ValueError:
        return False

    # Privacy first, and cheap: it short-circuits before any settings read.
    if _model_blocked_by_privacy(model_name, user_id, _privacy_blocks_remote):
        return False

    return (
        _model_availability_reason(
            model_name, cfg, user_id=user_id, _credentials_present=_credentials_present
        )
        is None
    )


def _model_blocked_by_privacy(
    model_name: str,
    user_id: str | None,
    _privacy_blocks_remote: bool | None,
) -> bool:
    """True if ADR 147 privacy mode blocks this (remote) model for the caller.

    The one copy of the privacy rule, shared by :func:`is_model_enabled` and
    :func:`model_disabled_reason`. With no hint, resolves the caller's policy;
    with a hint (``/v1/models`` and ``GET /api/v1/models`` compute it once per
    request), trusts it.
    """
    if _privacy_blocks_remote is None:
        from services.privacy_mode import blocks_remote_models
        from services.privacy_mode import is_remote_model

        return bool(blocks_remote_models(user_id) and is_remote_model(model_name))
    return bool(_privacy_blocks_remote and not is_local_model(model_name))


def _model_availability_reason(
    model_name: str,
    cfg: dict,
    *,
    user_id: str | None,
    _credentials_present: "CredentialSnapshot | None",
) -> "ModelDisabledReason | None":
    """Why a configured model is unusable *apart from privacy mode*, or ``None``.

    The one copy of the key / optional-toggle rules (see
    :func:`is_model_enabled` for the rules themselves).
    """
    api_key_env = cfg.get("api_key_env", "")
    if not api_key_env:
        return None

    # Household optional toggle is checked first in both auth modes.
    if cfg.get("optional"):
        from settings_store import get_setting

        store = get_metadata_store()
        toggled = get_setting(f"optional_{model_name}", store)
        if not (toggled and toggled.lower() in ("true", "1", "yes")):
            return "optional_disabled"

    # LUM-928: the resolver's own walk, for both auth modes and for callers with
    # or without a user — user → household → system → env (env only with sign-in
    # off; a switched-off user row stops it). ``app_settings`` is not a key
    # source: Core moves legacy dashboard keys into the system tier at start-up
    # (``services.llm_key_migration``). Imported at call time so tests can patch
    # the module attribute.
    from services.credential_tiers import SERVING_TIERS
    from services.llm_connector_map import key_tier

    tier = key_tier(user_id, api_key_env, snapshot=_credentials_present)
    return None if tier in SERVING_TIERS else "no_credentials"


def model_disabled_reason(
    model_name: str,
    *,
    user_id: str | None = None,
    _credentials_present: "CredentialSnapshot | None" = None,
    _privacy_blocks_remote: bool | None = None,
    _cfg: dict | None = None,
) -> "ModelDisabledReason | None":
    """Why a configured model is off for this caller, or ``None`` if it is on.

    Invariant, for every configured ``m``:
    ``is_model_enabled(m, ...) == (model_disabled_reason(m, ...) is None)``.

    Precedence is **availability first, privacy last** (LUM-881 draft ADR):
    ``"privacy_mode"`` is returned only when the model would otherwise be
    usable (key present, optional toggle on, or a keyless remote ``base_url``).
    A model with no key reads ``"no_credentials"`` whatever the privacy mode,
    so an admin who never added a cloud key is never told about privacy mode.
    Any future availability reason (e.g. a breaker state) must slot in before
    the privacy check for the same reason.

    A key the user switched off also reads ``"no_credentials"`` (LUM-850 / ADR-238:
    the disabled row stops the tier walk, so the model is off). A separate
    ``"disabled"`` reason would let a client say "switched off" instead of "no
    key"; it is a wire change (OpenAPI snapshot, web types), not done yet.

    Raises :class:`UnknownModelError` for a name that is not configured.
    Callers iterating ``get_all_models_config()`` must catch it: dynamic Ollama
    models can vanish between the listing and this lookup.

    ``_cfg`` (LUM-877) is a precomputed config for ``model_name``; when given,
    no lookup is made (``services.task_models`` already holds one model map).
    """
    cfg = _cfg if _cfg is not None else get_model_config(model_name)
    reason = _model_availability_reason(
        model_name, cfg, user_id=user_id, _credentials_present=_credentials_present
    )
    if reason is not None:
        return reason
    if _model_blocked_by_privacy(model_name, user_id, _privacy_blocks_remote):
        return "privacy_mode"
    return None


def get_llm_provider(
    model_name: str,
    *,
    user_id: str | None = None,
    approval: "ApprovedText | None" = None,
    breaker_scope: str | None = None,
    local_only: bool = False,
) -> LLMProvider:
    """Return a cached LLMProvider adapter for the given model name.

    An online model comes inside a fresh ``services.online_call_lock.OnlineCallLock``
    (LUM-1125), which looks at the privacy level again on every call. ``approval`` is the
    text the member approved: with it, the provider can be had at "Online AI, cleaned", and
    sends that text only.

    Plan ``llm_provider_keys_per_user_migration`` Pass 2.5: cache
    keys are now per-user for cloud models and shared for local
    models:

    * Cloud (``api_key_env`` set):
      ``"llm:<user_id or '_global'>:<model_name>"``. The
      ``_global`` slot is reachable **only** under
      ``AUTH_ENABLED=false`` (legacy single-user). Under auth-on,
      ``user_id is None`` raises :class:`TypeError` — programmer
      error to be loud about, not a runtime user-facing 4xx.
    * Local (no ``api_key_env``):
      ``"llm:_local:<model_name>"``. Single shared adapter
      regardless of caller — local models hold no per-user secret
      material. An online model without a key is kept per user, because
      the egress guard inside it asks for that user's privacy level.

    A model found by asking Ollama has its full tag in the key too, because its short name
    can move to another tag.

    Credential resolution for cloud models is delegated to
    :func:`services.llm_connector_map.effective_api_key`, which
    raises :class:`ConnectorNotConfigured` (mapped to HTTP 424 by
    the chat route) or :class:`CredentialUnavailable` (mapped to
    HTTP 503) on the documented failure shapes. ``get_llm_provider``
    propagates both unchanged.

    ``breaker_scope`` (LUM-1201) gives the caller an adapter and a circuit breaker of its
    own, so failures of background work cannot open the circuit that chat uses.

    ``local_only`` (LUM-1201) is for work whose text must not leave the house whatever the
    member's privacy level allows: ``PrivacyModeBlocked`` when the entry the adapter is built
    from is online, has a ``proxy_url`` or has an address outside the house. A check made
    before this call does not cover that. The member's level is not asked and no privacy
    block is recorded; a name that is gone raises :class:`UnknownModelError`.
    """
    from models.privacy_mode import OutboundUse
    from services.online_call_lock import OnlineCallLock
    from services.privacy_mode import PrivacyModeBlocked
    from services.privacy_mode import assert_remote_allowed
    from services.privacy_mode import assert_use_allowed

    use = OutboundUse.ONLINE_AI if approval is None else OutboundUse.ONLINE_AI_CLEANED
    if not local_only:
        assert_remote_allowed(model_name, user_id, use=use)
    # Everything below follows from this one entry. A name can stand for another model the
    # next time Ollama is asked, so the check above does not answer for ``cfg``.
    cfg = get_model_config(model_name)
    remote = not is_local_config(cfg)
    if local_only:
        from services.task_models import is_house_address

        if remote or cfg.get("proxy_url") or not is_house_address(cfg.get("base_url")):
            raise PrivacyModeBlocked(model_name)
    if remote:
        assert_use_allowed(model_name, user_id, use=use)

    def locked(provider):
        if not remote:
            return provider
        return OnlineCallLock(provider, model_name=model_name, user_id=user_id, approval=approval)

    api_key_env = cfg.get("api_key_env", "")

    from auth import auth_enabled

    if api_key_env:
        if auth_enabled() and not user_id:
            raise TypeError(
                "get_llm_provider: user_id (keyword-only) is required for "
                f"cloud model '{model_name}' when AUTH_ENABLED=true"
            )
    if api_key_env or remote:
        cache_key = f"llm:{user_id or '_global'}:{model_name}"
    else:
        cache_key = f"llm:_local:{model_name}"
    if cfg.get("dynamic_ollama"):
        # A short name can move to another tag the next time Ollama is asked.
        cache_key = f"{cache_key}:{cfg['model']}"
    if breaker_scope:
        # At the end, so the per-user invalidation by prefix still finds it.
        cache_key = f"{cache_key}:{breaker_scope}"

    if cache_key in _instances:
        return locked(_instances[cache_key])

    proxy = cfg.get("proxy_url")
    adapter_type = cfg["adapter"]

    if api_key_env:
        from services.llm_connector_map import effective_api_key

        effective_key = effective_api_key(user_id, api_key_env)
    else:
        effective_key = ""

    if adapter_type == "anthropic":
        from adapters.anthropic_llm import AnthropicLLM

        adapter = AnthropicLLM(
            model=cfg["model"],
            api_key=effective_key or "",
            base_url=proxy,
            thinking=cfg.get("thinking", "off"),
            thinking_budget=cfg.get("thinking_budget", 2048),
        )
    elif adapter_type == "openai":
        from adapters.openai_llm import OpenAILLM

        adapter = OpenAILLM(
            model=cfg["model"],
            base_url=proxy or cfg.get("base_url"),
            api_key=effective_key or None,
            context_budget=cfg.get("context_budget"),
            # An Ollama at an IP address counts; Ollama behind a LiteLLM proxy_url does not
            # (the adapter then talks to the proxy). One predicate for config and adapter.
            is_ollama=is_ollama_config(cfg) and not proxy,
            thinking_room=cfg.get("thinking_room", 0),
            tools_reasoning_effort=cfg.get("tools_reasoning_effort"),
            # Only when set, so a stand-in adapter without the keyword still works.
            **({"thinking_off": True} if cfg.get("thinking") == "off" else {}),
        )
    else:
        raise ValueError(f"Unknown adapter type '{adapter_type}' for model '{model_name}'")

    # LUM-553: optional scoped egress guard (inside circuit breaker).
    from services.circuit_breaker import wrap_llm_provider
    from services.egress_guard import wrap_llm_provider_egress

    adapter = wrap_llm_provider_egress(adapter, user_id=user_id, online=remote)
    # LUM-125: fail fast on repeated upstream failures instead of paying to
    # retry a dead model on every request. Keyed per user+model; kill-switch
    # via LUMOGIS_LLM_CIRCUIT_ENABLED=false.
    _instances[cache_key] = wrap_llm_provider(adapter, cache_key)

    _log.info(
        "LLM provider created: %s (adapter=%s, model=%s, cache_key=%s)",
        model_name,
        adapter_type,
        cfg["model"],
        cache_key,
    )
    return locked(_instances[cache_key])


def _check_background_model_defaults() -> None:
    """Boot-time check of every background model task (LUM-877).

    Generalises the ADR 026 gate (formerly a single signal-model check): the body
    lives in ``services.task_models.check_tasks_at_boot``. It warns about retired
    env vars, a malformed ``tasks:`` block and unsatisfiable listed entries, and
    under ``AUTH_ENABLED=true`` refuses to boot when a task that runs without a
    user has no keyless model candidate. An unexpected error in the check logs a
    warning and boot continues.

    Wired into ``main._enforce_auth_consistency``'s lifespan immediately after
    the auth-consistency gate, before the embedder ping or route registration.
    """
    from services import task_models

    task_models.check_tasks_at_boot()
    try:
        log_ollama_context_length()
    except Exception:
        _log.warning("ollama_context_length boot line failed", exc_info=True)
    try:
        _warn_ollama_outside_home()
    except Exception as exc:
        _log.warning("ollama_outside_home check failed (%s)", type(exc).__name__)


def get_vector_store() -> VectorStore:
    if "vector_store" not in _instances:
        backend = os.environ.get("VECTOR_STORE_BACKEND", "qdrant")
        if backend == "qdrant":
            from adapters.qdrant_store import QdrantStore

            _instances["vector_store"] = QdrantStore(
                url=os.environ.get("QDRANT_URL", "http://qdrant:6333")
            )
        else:
            raise ValueError(f"Unknown vector store backend: {backend}")
    return _instances["vector_store"]  # type: ignore[return-value]


def get_metadata_store() -> MetadataStore:
    if "metadata_store" not in _instances:
        backend = os.environ.get("METADATA_STORE_BACKEND", "postgres")
        if backend == "postgres":
            from adapters.postgres_store import PostgresStore

            store = PostgresStore(
                host=os.environ.get("POSTGRES_HOST", "postgres"),
                port=int(os.environ.get("POSTGRES_PORT", "5432")),
                user=os.environ.get("POSTGRES_USER", "lumogis"),
                password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
                dbname=os.environ.get("POSTGRES_DB", "lumogis"),
            )
            # Another thread may have put a store in place while this one was
            # connecting. Keep that one: replacing it would leave its users on a
            # store nobody closes (LUM-1148).
            kept = _instances.setdefault("metadata_store", store)
            if kept is not store:
                store.close()
            return kept  # type: ignore[return-value]
        else:
            raise ValueError(f"Unknown metadata store backend: {backend}")
    return _instances["metadata_store"]  # type: ignore[return-value]


def get_system_smtp_sender():
    """Return the cached transactional system mailer transport (LUM-65).

    The composition seam that keeps ``services.system_mail`` from importing
    ``adapters.system_smtp`` directly — services depend on the port, config
    binds the implementation.

    Paired with :func:`reset_system_smtp_sender`, which the System-mail admin
    routes call on every write. Without that eviction an admin could point the
    relay at a new host, run Send test, watch it pass against the **previous**
    host, and flip ``email_reset_enabled`` true for a configuration that has
    never actually delivered anything.
    """
    if "system_smtp_sender" not in _instances:
        from adapters.system_smtp import SystemSmtpSender

        _instances["system_smtp_sender"] = SystemSmtpSender()
    return _instances["system_smtp_sender"]


def reset_system_smtp_sender() -> None:
    """Drop the cached system mailer so the next send re-reads configuration."""
    _instances.pop("system_smtp_sender", None)


def get_embedder() -> Embedder:
    if "embedder" not in _instances:
        backend = os.environ.get("EMBEDDER_BACKEND", "ollama")
        if backend == "ollama":
            from adapters.ollama_embedder import OllamaEmbedder

            _instances["embedder"] = OllamaEmbedder(
                url=os.environ.get("OLLAMA_URL", "http://ollama:11434"),
                model=os.environ.get("EMBEDDING_MODEL", "nomic-embed-text"),
            )
        else:
            raise ValueError(f"Unknown embedder backend: {backend}")
    return _instances["embedder"]  # type: ignore[return-value]


def get_reranker():
    if "reranker" not in _instances:
        backend = os.environ.get("RERANKER_BACKEND", "none")
        if backend == "none":
            _instances["reranker"] = None
        elif backend == "bge":
            from adapters.bge_reranker import BGEReranker

            _instances["reranker"] = BGEReranker(
                model_name=os.environ.get("RERANKER_MODEL", "BAAI/bge-reranker-base"),
            )
        else:
            raise ValueError(f"Unknown reranker backend: {backend}")
    return _instances.get("reranker")


def get_recall_reranker():
    """Reranker for the MCP `recall` fusion tool (LUM-295).

    Mirrors :func:`get_reranker`'s backend-enum pattern but with its own env
    seam so recall can use the fast ``cross-encoder/ms-marco-MiniLM-L-6-v2``
    cross-encoder independently of the document-search reranker. Reuses the
    existing ``BGEReranker`` adapter (a model-agnostic ``sentence-transformers``
    ``CrossEncoder`` — zero new dependency). Returns ``None`` when the backend
    is ``none`` OR when ``sentence-transformers`` is unavailable OR the model
    fails to load — recall then returns raw RRF order rather than crashing.
    """
    if "recall_reranker" not in _instances:
        backend = os.environ.get("RECALL_RERANKER_BACKEND", "cross_encoder")
        if backend == "none":
            _instances["recall_reranker"] = None
        elif backend == "cross_encoder":
            model = os.environ.get("RECALL_RERANKER_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")
            try:
                from adapters.bge_reranker import BGEReranker

                _instances["recall_reranker"] = BGEReranker(model_name=model)
            except Exception as exc:  # noqa: BLE001 — degrade (e.g. no sentence-transformers)
                logging.getLogger(__name__).warning(
                    "recall reranker unavailable (model=%s) — recall returns RRF order: %s",
                    model,
                    exc,
                )
                _instances["recall_reranker"] = None
        else:
            raise ValueError(f"Unknown recall reranker backend: {backend}")
    return _instances.get("recall_reranker")


# --- Extractor auto-discovery ---

_extractor_registry: dict[str, callable] = {}

_ocr_adapters = {"ocr_extractor"}

# LUM-972: an extractor returns ``str`` (parsed by
# ``services.document_elements.elements_from_text``), ``list[DocElement]`` or
# ``ExtractResult``. Always read a file through
# ``services.document_elements.extract_elements``, never by calling it directly.
ExtractorFn = Callable[[str], "str | list[DocElement] | ExtractResult"]


def extractor(*extensions):
    """Decorator: registers a function as the extractor for given file extensions.

    The function takes a path and returns ``str`` or ``list[DocElement]`` (or an
    ``ExtractResult`` carrying OCR counts). ``str`` is parsed by
    ``services.document_elements.elements_from_text`` (LUM-972).
    """

    def decorator(fn):
        for ext in extensions:
            _extractor_registry[ext] = fn
        return fn

    return decorator


def is_extractor_ocr_enabled() -> bool:
    """``EXTRACTOR_OCR_ENABLED`` (default true). The one copy of this read."""
    return os.environ.get("EXTRACTOR_OCR_ENABLED", "true").lower() == "true"


_warned_bad_ocr_env: set[str] = set()


def _clamped_int_env(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        if name not in _warned_bad_ocr_env:
            _warned_bad_ocr_env.add(name)
            _log.warning("%s=%r is not an integer; using %d", name, raw, default)
        return default
    return max(lo, min(hi, value))


def get_extractor_ocr_dpi() -> int:
    """``EXTRACTOR_OCR_DPI`` — render resolution for PDF OCR (default 200, clamp 72..300)."""
    return _clamped_int_env("EXTRACTOR_OCR_DPI", 200, 72, 300)


def get_extractor_ocr_min_page_chars() -> int:
    """``EXTRACTOR_OCR_MIN_PAGE_CHARS`` — PDF pages with fewer characters are OCR candidates."""
    return _clamped_int_env("EXTRACTOR_OCR_MIN_PAGE_CHARS", 20, 0, 500)


# Per-call OCR page cap (LUM-1017). A contextvar for the same reason as the time budget
# below: the extractor signature ``fn(path)`` stays unchanged. The chat attachment read
# wraps its extractor call in ``extractor_ocr_page_cap``; the Library keeps the env value.
_ocr_page_cap: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "extractor_ocr_page_cap", default=None
)


@contextlib.contextmanager
def extractor_ocr_page_cap(n: int):
    """Lower the OCR page cap of every extractor call made inside the ``with`` block.

    It can only lower the env value, never raise it (``min`` in the getter). ``0`` means
    no OCR pages at all.
    """
    token = _ocr_page_cap.set(max(0, int(n)))
    try:
        yield
    finally:
        _ocr_page_cap.reset(token)


def get_extractor_ocr_max_pages() -> int:
    """``EXTRACTOR_OCR_MAX_PAGES`` — most pages OCR'd per PDF (default 100, clamp 0..5000).

    Lowered, never raised, by an enclosing ``extractor_ocr_page_cap`` (LUM-1017).
    """
    env_value = _clamped_int_env("EXTRACTOR_OCR_MAX_PAGES", 100, 0, 5000)
    override = _ocr_page_cap.get()
    return env_value if override is None else min(env_value, override)


def get_chat_attachment_max_image_bytes() -> int:
    """``LUMOGIS_CHAT_ATTACHMENT_MAX_IMAGE_MB`` — largest chat photo (default 20, clamp 1..100)."""
    return _clamped_int_env("LUMOGIS_CHAT_ATTACHMENT_MAX_IMAGE_MB", 20, 1, 100) * 1024 * 1024


def get_chat_attachment_ocr_max_pages() -> int:
    """``LUMOGIS_CHAT_ATTACHMENT_OCR_MAX_PAGES`` — scanned-PDF pages the chat read OCRs.

    Default 20, clamp 0..500. The Library keeps ``EXTRACTOR_OCR_MAX_PAGES``.
    """
    return _clamped_int_env("LUMOGIS_CHAT_ATTACHMENT_OCR_MAX_PAGES", 20, 0, 500)


# Per-file OCR wall-clock budget (LUM-972). A contextvar, so the extractor
# signature ``fn(path)`` stays unchanged: a caller that wants a tighter budget
# (an email attachment) wraps the call in ``extractor_ocr_time_budget``.
_OCR_FILE_BUDGET_DEFAULT_S = 300.0
_ocr_time_budget: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "extractor_ocr_time_budget", default=None
)


@contextlib.contextmanager
def extractor_ocr_time_budget(seconds: float):
    """Bound the OCR time of every extractor call made inside the ``with`` block."""
    token = _ocr_time_budget.set(float(seconds))
    try:
        yield
    finally:
        _ocr_time_budget.reset(token)


def get_extractor_ocr_time_budget_s() -> float:
    value = _ocr_time_budget.get()
    return _OCR_FILE_BUDGET_DEFAULT_S if value is None else value


def get_extractors() -> dict[str, callable]:
    if "extractors" not in _instances:
        import importlib
        import pkgutil

        from adapters import __path__ as adapters_path

        ocr_enabled = is_extractor_ocr_enabled()
        for _, name, _ in pkgutil.iter_modules(adapters_path):
            if name in _ocr_adapters and not ocr_enabled:
                continue
            try:
                importlib.import_module(f"adapters.{name}")
            except ImportError:
                _log.debug("Skipping adapter %s (missing deps)", name)
        _instances["extractors"] = dict(_extractor_registry)
    return _instances["extractors"]


def get_notifier():
    """Return a cached Notifier adapter.

    NOTIFIER_BACKEND env var:
      "ntfy"  -> NtfyNotifier (posts to ntfy server at NTFY_URL)
      "none"  -> NullNotifier (no-op, default)
    """
    if "notifier" not in _instances:
        backend = os.environ.get("NOTIFIER_BACKEND", "none")
        if backend == "ntfy":
            from adapters.ntfy_notifier import NtfyNotifier

            _instances["notifier"] = NtfyNotifier()
        else:
            from adapters.null_notifier import NullNotifier

            _instances["notifier"] = NullNotifier()
        _log.info("Notifier: %s (backend=%s)", type(_instances["notifier"]).__name__, backend)
    return _instances["notifier"]


# ---------------------------------------------------------------------------
# Notification dispatcher + channel adapters (LUM-93 / ADR 077)
# ---------------------------------------------------------------------------

_notification_channel_instances: dict[str, object] = {}
_tier_policies_cache: dict | None = None


def reset_notification_factories() -> None:
    """Clear notification singletons between tests."""
    global _tier_policies_cache
    _notification_channel_instances.clear()
    _tier_policies_cache = None
    _instances.pop("notification_channels", None)


def get_tier_policies_cache():
    return _tier_policies_cache


def set_tier_policies_cache(value: dict) -> None:
    global _tier_policies_cache
    _tier_policies_cache = value


def invalidate_tier_policy_cache() -> None:
    global _tier_policies_cache
    _tier_policies_cache = None


# --- Per-user email taxonomy cache (LUM-629) -------------------------------
# Bounded (evict-oldest) so a multi-user instance can't grow it without limit,
# and guarded by a dedicated lock: it is read from the scheduler poll thread and
# written from route handlers. The tier-policy trio above is followed for shape
# only — it has no lock, so this cache brings its own.
import collections as _collections  # noqa: E402

_EMAIL_TAXONOMY_CACHE_MAX = 256
_email_taxonomy_cache: "_collections.OrderedDict[str, dict]" = _collections.OrderedDict()
_email_taxonomy_cache_lock = threading.Lock()


def get_email_taxonomy_cache(user_id: str) -> dict | None:
    with _email_taxonomy_cache_lock:
        value = _email_taxonomy_cache.get(user_id)
        if value is not None:
            _email_taxonomy_cache.move_to_end(user_id)
        return value


def set_email_taxonomy_cache(user_id: str, value: dict) -> None:
    with _email_taxonomy_cache_lock:
        _email_taxonomy_cache[user_id] = value
        _email_taxonomy_cache.move_to_end(user_id)
        while len(_email_taxonomy_cache) > _EMAIL_TAXONOMY_CACHE_MAX:
            _email_taxonomy_cache.popitem(last=False)


def invalidate_email_taxonomy_cache(user_id: str | None = None) -> None:
    with _email_taxonomy_cache_lock:
        if user_id is None:
            _email_taxonomy_cache.clear()
        else:
            _email_taxonomy_cache.pop(user_id, None)


def get_notification_channels():
    """Return cached channel adapter singletons keyed by :class:`ChannelId` value."""
    if "notification_channels" not in _instances:
        from models.notifications import ChannelId
        from services.notifications.channels.in_app_channel import InAppChannel
        from services.notifications.channels.ntfy_channel import NtfyChannel
        from services.notifications.channels.web_push_channel import WebPushChannel

        channels = {
            ChannelId.NTFY: NtfyChannel(),
            ChannelId.WEB_PUSH: WebPushChannel(),
            ChannelId.IN_APP: InAppChannel(),
        }
        _instances["notification_channels"] = channels
        _log.info(
            "Notification channels wired: %s",
            ", ".join(c.value for c in channels),
        )
    return _instances["notification_channels"]


def is_mcp_enabled() -> bool:
    """Connected AI apps: the ``/mcp`` endpoint and the keys for it (LUM-1192).

    Off unless someone turns it on; an unknown value is off.
    """
    return os.environ.get("LUMOGIS_MCP_ENABLED", "false").strip().lower() in (
        "true",
        "1",
        "yes",
        "on",
    )


def is_injection_sanitiser_enabled() -> bool:
    return os.environ.get("INJECTION_SANITISER_ENABLED", "true").strip().lower() in (
        "true",
        "1",
        "yes",
        "on",
    )


def get_injection_context_rescan() -> bool:
    """Per-passage re-scan of looked-up context at chat time (LUM-976), default on.

    ``INJECTION_CONTEXT_RESCAN=false`` stops only this re-scan; the checks at ingest and on
    tool results stay on.
    """
    return os.environ.get("INJECTION_CONTEXT_RESCAN", "true").strip().lower() in (
        "true",
        "1",
        "yes",
        "on",
    )


def get_tool_chain_cap() -> int:
    raw = os.environ.get("TOOL_CHAIN_CAP", "10")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 10


def get_injection_scanner():
    """Return cached injection scanner singleton (currently only ``null`` / passthrough).

    Mirrors :func:`get_notifier` extensibility: future scanners plug in behind
    ``INJECTION_SCANNER`` without refactoring call sites.
    """
    if "injection_scanner" not in _instances:
        backend = os.environ.get("INJECTION_SCANNER", "null").strip().lower()
        if backend != "null":
            raise RuntimeError(
                f"Unsupported INJECTION_SCANNER={backend!r} (only 'null' shipped in this release). "
                "If startup must proceed without this adapter, disable pattern loading via "
                "INJECTION_SANITISER_ENABLED=false in .env."
            )
        from adapters.null_injection_scanner import NullInjectionScanner

        _instances["injection_scanner"] = NullInjectionScanner()
        _log.info("Injection scanner adapter: NullInjectionScanner")
    return _instances["injection_scanner"]


def is_secrets_scanner_enabled() -> bool:
    """LUM-361 — gate the user-config secrets scan (secure-by-default: on)."""

    return os.environ.get("SECRETS_SCANNER_ENABLED", "true").strip().lower() in (
        "true",
        "1",
        "yes",
        "on",
    )


def get_secrets_scanner():
    """Return the cached secrets scanner singleton (LUM-361).

    Real :class:`services.secrets_scanner.PatternSecretsScanner` when enabled;
    :class:`adapters.null_secrets_scanner.NullSecretsScanner` (passthrough) when
    ``SECRETS_SCANNER_ENABLED=false``. Mirrors :func:`get_injection_scanner`.
    """
    if "secrets_scanner" not in _instances:
        if is_secrets_scanner_enabled():
            from services.secrets_scanner import PatternSecretsScanner

            _instances["secrets_scanner"] = PatternSecretsScanner()
            _log.info("Secrets scanner adapter: PatternSecretsScanner")
        else:
            from adapters.null_secrets_scanner import NullSecretsScanner

            _instances["secrets_scanner"] = NullSecretsScanner()
            _log.info("Secrets scanner disabled via SECRETS_SCANNER_ENABLED — NullSecretsScanner")
    return _instances["secrets_scanner"]


def is_tool_result_scanner_enabled() -> bool:
    """LUM-362 — gate the live tool-result injection scan (secure-by-default: on)."""

    return os.environ.get("TOOL_RESULT_SCANNER_ENABLED", "true").strip().lower() in (
        "true",
        "1",
        "yes",
        "on",
    )


def get_tool_result_scanner():
    """Return the cached tool-result injection scanner singleton (LUM-362).

    Real :class:`services.tool_result_scanner.PatternToolResultScanner` when
    enabled; :class:`adapters.null_tool_result_scanner.NullToolResultScanner`
    (passthrough) when ``TOOL_RESULT_SCANNER_ENABLED=false``.
    """
    if "tool_result_scanner" not in _instances:
        if is_tool_result_scanner_enabled():
            from services.tool_result_scanner import PatternToolResultScanner

            _instances["tool_result_scanner"] = PatternToolResultScanner()
            _log.info("Tool-result scanner adapter: PatternToolResultScanner")
        else:
            from adapters.null_tool_result_scanner import NullToolResultScanner

            _instances["tool_result_scanner"] = NullToolResultScanner()
            _log.info(
                "Tool-result scanner disabled via TOOL_RESULT_SCANNER_ENABLED — "
                "NullToolResultScanner"
            )
    return _instances["tool_result_scanner"]


def warmup_injection_sanitiser() -> None:
    """Eager-load YAML regex table + scanner before ``Startup complete``.

    Raises :class:`RuntimeError` carrying ``INJECTION_SANITISER_ENABLED=false``
    remediation when patterns are malformed or inaccessible.
    """
    if not is_injection_sanitiser_enabled():
        _log.info("Injection sanitiser disabled via INJECTION_SANITISER_ENABLED")
        return
    try:
        from services.injection_sanitiser import ensure_patterns_loaded

        ensure_patterns_loaded()
        get_injection_scanner().scan("")
    except Exception as exc:
        raise RuntimeError(
            f"Injection sanitiser startup failed: {exc}. "
            "Remediation: fix orchestrator/data/injection_patterns.yaml (or "
            "INJECTION_PATTERN_FILE) or set INJECTION_SANITISER_ENABLED=false in .env."
        ) from exc


def get_scheduler():
    """Return the shared APScheduler BackgroundScheduler singleton.

    The scheduler is created here but NOT started — call scheduler.start()
    from main.py lifespan so startup order is controlled.
    """
    if "scheduler" not in _instances:
        from apscheduler.schedulers.background import BackgroundScheduler

        scheduler = BackgroundScheduler(
            job_defaults={
                "misfire_grace_time": 60,
                "coalesce": True,
                "max_instances": 1,
            }
        )
        _instances["scheduler"] = scheduler
        _log.info("APScheduler BackgroundScheduler created")
    return _instances["scheduler"]


def _resolve_default_graph_bank() -> str:
    from services import banks

    raw = os.environ.get("LUMOGIS_GRAPH_DEFAULT_BANK", "personal").strip() or "personal"
    try:
        return banks.validate_bank_for_write(raw)
    except ValueError:
        _log.error(
            "LUMOGIS_GRAPH_DEFAULT_BANK invalid %r — falling back to personal",
            raw,
        )
        return "personal"


def _graph_store_cache_key(bank: str) -> str:
    return f"graph_store:{bank}"


def get_graph_store(bank: str | None = None):
    """Return a bank-scoped GraphStore singleton, or None when graph is disabled.

    When ``bank`` is omitted, ``LUMOGIS_GRAPH_DEFAULT_BANK`` (default ``personal``)
    selects the household KG graph. MCP ``entity_edges`` and codegraph pass an
    explicit bank id (``coding``, ``personal``, ``default``).
    """
    global _graph_store_import_warning_emitted, _falkordb_legacy_graph_name_warned

    from services import banks

    resolved_bank = (
        banks.falkordb_graph_name(bank) if bank is not None else _resolve_default_graph_bank()
    )
    cache_key = _graph_store_cache_key(resolved_bank)

    if cache_key not in _instances:
        backend = os.environ.get("GRAPH_BACKEND", "none")
        if backend == "falkordb":
            try:
                from adapters.falkordb_store import FalkorDBStore

                url = os.environ.get("FALKORDB_URL", "redis://falkordb:6379")
                graph_name = banks.falkordb_graph_name(resolved_bank)
                legacy_name = os.environ.get("FALKORDB_GRAPH_NAME", "lumogis")
                if legacy_name != graph_name and not _falkordb_legacy_graph_name_warned:
                    _falkordb_legacy_graph_name_warned = True
                    _log.warning(
                        "FALKORDB_GRAPH_NAME=%s is deprecated for routing; using bank graph %s",
                        legacy_name,
                        graph_name,
                    )
                _instances[cache_key] = FalkorDBStore(url=url, graph_name=graph_name)
                _log.info("GraphStore: FalkorDB at %s graph=%s", url, graph_name)
            except ImportError as exc:
                _instances[cache_key] = None
                if not _graph_store_import_warning_emitted:
                    _graph_store_import_warning_emitted = True
                    _log.warning(
                        "FalkorDB graph store unavailable — continuing without GraphStore",
                        extra={
                            "event": "graph_store_unavailable",
                            "reason": "falkordb_adapter_import_error",
                            "exc_type": type(exc).__name__,
                        },
                    )
        else:
            _instances[cache_key] = None
            _log.info("GraphStore: disabled (GRAPH_BACKEND=%s)", backend)
    return _instances.get(cache_key)


def ensure_memories_qdrant_indexes(vs: VectorStore | None = None) -> None:
    """Ensure Qdrant payload indexes for the MCP ``memories`` collection (LUM-293)."""
    global _memories_qdrant_indexes_ensured

    if _memories_qdrant_indexes_ensured:
        return
    vs = vs if vs is not None else get_vector_store()
    if vs is None:
        return
    from services.memories import COLLECTION

    try:
        vs.ensure_tenant_payload_index(COLLECTION, "bank")
        vs.ensure_payload_index(COLLECTION, "user_id")
        _memories_qdrant_indexes_ensured = True
    except Exception as exc:  # noqa: BLE001 — degrade search, never block writes.
        _log.warning(
            "memories Qdrant index bootstrap failed (recall may scan full payload): %s",
            exc,
        )


# ---------------------------------------------------------------------------
# KG quality / graph parameter getters — DB-first, env-var fallback
# ---------------------------------------------------------------------------


def get_entity_quality_lower() -> float:
    """Entities scoring below this threshold are discarded immediately.

    DB key: entity_quality_lower. Env fallback: ENTITY_QUALITY_LOWER (0.35).
    """
    raw = _get_setting("entity_quality_lower", os.environ.get("ENTITY_QUALITY_LOWER", "0.35"))
    try:
        return float(raw)
    except (ValueError, TypeError):
        return 0.35


def get_entity_quality_upper() -> float:
    """Entities scoring between lower and upper are staged; at or above upper are normal.

    DB key: entity_quality_upper. Env fallback: ENTITY_QUALITY_UPPER (0.60).
    """
    raw = _get_setting("entity_quality_upper", os.environ.get("ENTITY_QUALITY_UPPER", "0.60"))
    try:
        return float(raw)
    except (ValueError, TypeError):
        return 0.60


def get_entity_promote_on_mention_count() -> int:
    """Staged entity is auto-promoted when mention_count reaches this value.

    DB key: entity_promote_on_mention_count. Env fallback: ENTITY_PROMOTE_ON_MENTION_COUNT (3).
    """
    raw = _get_setting(
        "entity_promote_on_mention_count",
        os.environ.get("ENTITY_PROMOTE_ON_MENTION_COUNT", "3"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 3


def get_entity_quality_fail_open() -> bool:
    """When True, scorer exceptions return original entities unchanged (fail-open).

    DB key: entity_quality_fail_open. Env fallback: ENTITY_QUALITY_FAIL_OPEN (true).
    """
    raw = _get_setting(
        "entity_quality_fail_open",
        os.environ.get("ENTITY_QUALITY_FAIL_OPEN", "true"),
    )
    return raw.strip().lower() in ("1", "true", "yes", "on")


def get_graph_edge_quality_threshold() -> float:
    """Minimum edge_quality score for RELATES_TO edges to appear in queries.

    Edges scored below this threshold are filtered from ego_network results.
    Edges with NULL edge_quality (pre-scoring) use co_occurrence_count gate only.

    DB key: graph_edge_quality_threshold. Env fallback: GRAPH_EDGE_QUALITY_THRESHOLD (0.3).
    """
    raw = _get_setting(
        "graph_edge_quality_threshold",
        os.environ.get("GRAPH_EDGE_QUALITY_THRESHOLD", "0.3"),
    )
    try:
        return float(raw)
    except (ValueError, TypeError):
        return 0.3


# Keep the old name as an alias so existing callers (query.py import-time read) don't break.
def get_edge_quality_threshold() -> float:
    """Alias for get_graph_edge_quality_threshold() — preserved for backward compatibility."""
    return get_graph_edge_quality_threshold()


def get_cooccurrence_threshold() -> int:
    """Minimum co-occurrence count before RELATES_TO edges are visible in queries.

    DB key: graph_cooccurrence_threshold. Env fallback: GRAPH_COOCCURRENCE_THRESHOLD (3).
    """
    raw = _get_setting(
        "graph_cooccurrence_threshold",
        os.environ.get("GRAPH_COOCCURRENCE_THRESHOLD", "3"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 3


def get_graph_min_mention_count() -> int:
    """Entities mentioned fewer times than this are hidden from graph queries.

    DB key: graph_min_mention_count. Env fallback: GRAPH_MIN_MENTION_COUNT (2).
    """
    raw = _get_setting(
        "graph_min_mention_count",
        os.environ.get("GRAPH_MIN_MENTION_COUNT", "2"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 2


def _safe_int_env(var: str, default: int, *, minimum: int | None = None) -> int:
    raw = os.environ.get(var)
    if raw is None or str(raw).strip() == "":
        v = default
    else:
        try:
            v = int(str(raw).strip())
        except (ValueError, TypeError):
            _log.warning("Invalid int for %s=%r — using default %s", var, raw, default)
            v = default
    if minimum is not None:
        v = max(minimum, v)
    return v


def get_user_last_seen_throttle_seconds() -> int:
    """Minimum gap between ``users.last_seen_at`` touches per user (LUM-334).

    Read by the authenticated-request touch in ``auth.py`` (in-process skip) and
    passed to ``services.users.touch_last_seen`` (DB-level conditional UPDATE).
    """
    return _safe_int_env("USER_LAST_SEEN_THROTTLE_SECONDS", 300, minimum=0)


def _safe_float_env(var: str, default: float) -> float:
    raw = os.environ.get(var)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(str(raw).strip())
    except (ValueError, TypeError):
        _log.warning("Invalid float for %s=%r — using default %s", var, raw, default)
        return default


def _env_bool(var: str, default: bool) -> bool:
    raw = os.environ.get(var)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def get_note_link_reads_enabled() -> bool:
    """Whether Core reads the page behind a link saved in a note (LUM-1102).

    ``LUMOGIS_NOTE_LINK_READS=false`` stops every link read for the whole install,
    whatever the privacy levels say. Default on. Not cached.
    """
    return _env_bool("LUMOGIS_NOTE_LINK_READS", True)


def get_context_entity_budget() -> int:
    """Max entities considered for CONTEXT_BUILDING after ranking (default 5)."""
    return _safe_int_env("LUMOGIS_CONTEXT_ENTITY_BUDGET", 5, minimum=1)


def get_context_entity_semantic_enabled() -> bool:
    """When true, run optional Qdrant semantic top-up for CONTEXT_BUILDING."""
    return _env_bool("LUMOGIS_CONTEXT_BUILDER_SEMANTIC", False)


def get_context_entity_semantic_topk() -> int:
    return _safe_int_env("LUMOGIS_CONTEXT_BUILDER_SEMANTIC_TOPK", 5, minimum=1)


def get_context_entity_semantic_threshold() -> float:
    return _safe_float_env("LUMOGIS_CONTEXT_BUILDER_SEMANTIC_THRESHOLD", 0.75)


def get_context_entity_rank_alpha() -> float:
    return _safe_float_env("LUMOGIS_CONTEXT_ENTITY_RANK_ALPHA", 1.0)


def get_context_entity_rank_beta() -> float:
    return _safe_float_env("LUMOGIS_CONTEXT_ENTITY_RANK_BETA", 0.5)


def get_context_entity_rank_gamma() -> float:
    return _safe_float_env("LUMOGIS_CONTEXT_ENTITY_RANK_GAMMA", 0.0)


def get_context_entity_rank_delta() -> float:
    return _safe_float_env("LUMOGIS_CONTEXT_ENTITY_RANK_DELTA", 0.0)


def get_context_entity_explicit_bonus() -> float:
    return _safe_float_env("LUMOGIS_CONTEXT_ENTITY_EXPLICIT_BONUS", 1.0)


def get_auto_rag_enabled() -> bool:
    """When true, chat may inject document chunks before the LLM (LUM-308).

    On by default since 0.14.1: the default local model has no tools, so
    without it Chat never read the household's documents.
    """
    return _env_bool("LUMOGIS_AUTO_RAG_ENABLED", True)


def get_share_inline_max_chunks() -> int:
    """Max document chunk_count still projected INLINE on the raw publish route.

    LUM-157 (finding-1, availability): the raw ``POST /api/v1/files/{id}/publish``
    projects content synchronously (scroll + N chunk upserts on the request
    thread). Documents with more chunks than this threshold are routed to the
    background ``share_document`` job instead, so a large share never blocks the
    request thread. The user-facing documents route (``/api/v1/documents/{id}/publish``)
    always uses the background job regardless of this value.
    """
    return _safe_int_env("LUMOGIS_SHARE_INLINE_MAX_CHUNKS", 50, minimum=1)


def get_auto_rag_top_k_pre() -> int:
    return _safe_int_env("LUMOGIS_AUTO_RAG_TOP_K_PRE", 20, minimum=1)


def get_auto_rag_top_k_post() -> int:
    return _safe_int_env("LUMOGIS_AUTO_RAG_TOP_K_POST", 3, minimum=1)


def get_auto_rag_min_rerank_score() -> float:
    return _safe_float_env("LUMOGIS_AUTO_RAG_MIN_RERANK_SCORE", 0.0)


def get_auto_rag_min_bi_encoder_score() -> float:
    """Dense cosine floor without a reranker; hybrid rows are gated on their cosine (LUM-1044)."""
    return _safe_float_env("LUMOGIS_AUTO_RAG_MIN_BI_ENCODER_SCORE", 0.55)


def get_auto_rag_max_tokens() -> int:
    return _safe_int_env("LUMOGIS_AUTO_RAG_MAX_TOKENS", 512, minimum=1)


def get_document_chat_top_k_pre() -> int:
    """Scoped retrieval of one attached document: candidates fetched before rerank.

    The name is kept from the retired document chat (LUM-175, LUM-1030).
    """
    return _safe_int_env("LUMOGIS_DOCUMENT_CHAT_TOP_K_PRE", 40, minimum=1)


def get_document_chat_top_k_post() -> int:
    """Scoped retrieval of one attached document: chunks kept after rerank.

    The name is kept from the retired document chat (LUM-175, LUM-1030).
    """
    return _safe_int_env("LUMOGIS_DOCUMENT_CHAT_TOP_K_POST", 12, minimum=1)


# ---------------------------------------------------------------------------
# LUM-330 — inbox watch / poll / quarantine
# ---------------------------------------------------------------------------

InboxMode = Literal["event", "poll", "off"]


def get_workspace_path() -> Path:
    """Resolved workspace root (``WORKSPACE_PATH``, default ``/workspace``)."""
    return Path(os.environ.get("WORKSPACE_PATH", "/workspace")).expanduser().resolve(strict=False)


def get_inbox_path() -> Path:
    """Pure inbox directory resolver — no mkdir (safe for ``/healthz``)."""
    raw = os.environ.get("LUMOGIS_INBOX_PATH", "/workspace/inbox").strip()
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        return candidate.resolve(strict=False)
    return (get_workspace_path() / candidate).resolve(strict=False)


def get_integrity_check_enabled() -> bool:
    """``LUMOGIS_INTEGRITY_CHECK_ENABLED`` (default on): the nightly data check (LUM-970)."""
    raw = os.environ.get("LUMOGIS_INTEGRITY_CHECK_ENABLED", "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


INTEGRITY_CHECK_DEFAULT_CRON = "30 4 * * *"


def get_integrity_check_cron() -> tuple[str, str, str, str, str]:
    """``LUMOGIS_INTEGRITY_CHECK_CRON`` as ``(minute, hour, day, month, day_of_week)``.

    Five whitespace-separated fields, like APScheduler's other cron jobs; anything
    else logs a warning and uses the default (04:30, after the 03:00 backup).
    """
    raw = os.environ.get("LUMOGIS_INTEGRITY_CHECK_CRON", "").strip()
    fields = raw.split()
    if raw and len(fields) != 5:
        _log.warning(
            "LUMOGIS_INTEGRITY_CHECK_CRON=%r is not five cron fields; using %r",
            raw,
            INTEGRITY_CHECK_DEFAULT_CRON,
        )
        fields = []
    if not fields:
        fields = INTEGRITY_CHECK_DEFAULT_CRON.split()
    return (fields[0], fields[1], fields[2], fields[3], fields[4])


def get_integrity_checksum_budget_seconds() -> int:
    """``LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS`` (default 600; 0 turns checksums off)."""
    raw = os.environ.get("LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS", "").strip()
    if not raw:
        return 600
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        _log.warning(
            "LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS=%r is not an integer >= 0; using 600", raw
        )
        return 600
    return value


def get_quarantine_path() -> Path:
    """Quarantine directory beside inbox under workspace (not inside watched tree)."""
    return get_workspace_path() / "quarantine"


def resolve_uploads_path() -> Path:
    """Pure uploads directory resolver — no mkdir (safe for status reads)."""
    raw = os.environ.get("LUMOGIS_UPLOADS_PATH", "").strip()
    if raw:
        path = Path(raw).expanduser()
    else:
        path = get_workspace_path() / "uploads"
    return path.resolve(strict=False)


def get_uploads_path() -> Path:
    """Persistent push-ingest store under workspace (``uploads/`` by default)."""
    resolved = resolve_uploads_path()
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


_FORBIDDEN_INGEST_PATHS = frozenset({"/", "/etc", "/root"})


def _parse_json_path_list_env(name: str) -> list[str] | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        _log.warning("Invalid JSON in %s: %r", name, raw[:120])
        return None
    if not isinstance(parsed, list):
        _log.warning("%s must be a JSON array, got %r", name, type(parsed).__name__)
        return None
    out: list[str] = []
    for item in parsed:
        s = str(item).strip()
        if s:
            out.append(s)
    return out or None


def get_ingest_paths_allowed_prefixes() -> list[str]:
    """Comma-separated container path prefixes allowed for ingest_paths PUT validation."""
    raw = os.environ.get("INGEST_PATHS_ALLOWED_PREFIX", "/data").strip()
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts or ["/data"]


def get_configured_ingest_paths() -> list[str]:
    """Library folders named by explicit configuration only.

    ``INGEST_PATHS`` (JSON list), else ``FILESYSTEM_ROOT``, else ``[]``. Anything
    that *starts* a library scan (Rescan, the startup scan, the ``ingest_folder``
    batch handler) must use this, so the implicit ``$HOME`` fallback of
    :func:`get_effective_ingest_paths` never becomes a library (LUM-884).
    """
    paths = _parse_json_path_list_env("INGEST_PATHS")
    if paths:
        return paths
    fs = os.environ.get("FILESYSTEM_ROOT", "").strip()
    if fs:
        return [fs]
    return []


def get_effective_ingest_paths() -> list[str]:
    """Container/runtime paths for search, tools, and ingest-path watchers.

    Read-side callers only: falls back to ``$HOME`` when nothing is configured.
    """
    return get_configured_ingest_paths() or [str(Path.home())]


def get_effective_ingest_paths_host() -> list[str]:
    """Host/operator paths shown on GET /settings (INGEST_PATHS_HOST or FILESYSTEM_ROOT_HOST)."""
    paths = _parse_json_path_list_env("INGEST_PATHS_HOST")
    if paths:
        return paths
    host = os.environ.get("FILESYSTEM_ROOT_HOST", os.environ.get("FILESYSTEM_ROOT", "")).strip()
    if host:
        return [host]
    return []


def get_ingest_paths_owner_user_id() -> str:
    """User that owns files ingested from configured ingest paths."""
    explicit = _owner_from_env("INGEST_PATHS_OWNER_USER_ID")
    if explicit is not None:
        return explicit
    return get_inbox_owner_user_id()


def get_ingest_paths_watch_mode() -> str:
    """``event`` (watchdog) or ``off`` — see ``INGEST_PATHS_WATCH_MODE``."""
    raw = os.environ.get("INGEST_PATHS_WATCH_MODE", "event").strip().lower()
    return raw if raw in ("event", "off") else "event"


def get_library_watch_mode() -> str:
    """``event``, ``poll`` or ``off``, once an admin has decided about the family folder.

    ``poll`` compares the folder with its last listing, for mounts that send no file
    events (SMB, Docker Desktop). Before that decision ``INGEST_PATHS_WATCH_MODE=poll``
    is an unknown value and :func:`get_ingest_paths_watch_mode` reads it as ``event``.
    """
    raw = os.environ.get("INGEST_PATHS_WATCH_MODE", "event").strip().lower()
    return raw if raw in ("event", "poll", "off") else "event"


def get_ingest_paths_poll_interval_s() -> int:
    """Seconds between two folder comparisons in ``poll`` mode (at least 10)."""
    return _safe_int_env("INGEST_PATHS_POLL_INTERVAL_S", 60, minimum=10)


def get_ingest_paths_watch_enabled() -> bool:
    """True when an owner is configured and watch mode is not ``off``."""
    if get_ingest_paths_watch_mode() == "off":
        return False
    return bool(get_ingest_paths_owner_user_id())


def migrate_filesystem_root_to_ingest_paths(store) -> None:
    """Wrap legacy app_settings ``filesystem_root`` into ``ingest_paths`` JSON once."""
    from settings_store import get_setting
    from settings_store import put_settings

    legacy = get_setting("filesystem_root", store)
    if not legacy or not legacy.strip():
        return
    if get_setting("ingest_paths", store):
        return
    put_settings(
        store,
        {
            "ingest_paths": json.dumps([legacy.strip()]),
            "filesystem_root": "",
        },
    )


def get_pending_ingest_paths(store) -> list[str] | None:
    """Pending ingest path list from app_settings (runs legacy migration first)."""
    from settings_store import get_setting

    migrate_filesystem_root_to_ingest_paths(store)
    raw = get_setting("ingest_paths", store)
    if raw is None or not str(raw).strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        _log.warning("Invalid ingest_paths JSON in app_settings: %r", raw[:120])
        return None
    if not isinstance(parsed, list):
        return None
    out = [str(p).strip() for p in parsed if str(p).strip()]
    return out or None


def host_ingest_allowed_prefixes() -> list[str]:
    """Prefixes allowed for index>=1 host-picker paths inside the container."""
    prefixes = list(get_ingest_paths_allowed_prefixes())
    if Path("/host").exists():
        host_root = str(Path("/host").resolve(strict=False))
        if host_root not in prefixes:
            prefixes.append(host_root)
    return prefixes


def host_ingest_path_to_container(index: int, host_path: str) -> str:
    """Map stored ingest path to container path for INGEST_PATHS env."""
    if index == 0:
        return host_ingest_path_to_container_index0(host_path)
    from compose_ingest_binds import extra_container_path

    return extra_container_path(index)


def host_ingest_path_to_container_index0(host_path: str) -> str:
    """Map primary (host) ingest path to the container path used for allowlist checks.

    Index-0 paths are host/OS paths from the overlay; validation uses the in-container
    mount (``FILESYSTEM_ROOT``), not the raw host string.
    """
    _ = host_path  # browse/PUT may change host path before restart; mount stays until recreate
    return os.environ.get("FILESYSTEM_ROOT", "/data").strip() or "/data"


def resolved_path_under_prefix(path: str, prefixes: list[str] | None = None) -> bool:
    """True when *path* is under any allowed prefix (safe prefix, not naive startswith)."""
    resolved = Path(path).expanduser().resolve(strict=False)
    resolved_str = str(resolved)
    for prefix in prefixes or get_ingest_paths_allowed_prefixes():
        root = Path(prefix).expanduser().resolve(strict=False)
        root_str = str(root)
        if resolved_str == root_str or resolved_str.startswith(root_str + os.sep):
            return True
    return False


# Characters an indexed-folder path may not contain (LUM-1019). Cc: control characters
# (line breaks, tab, DEL, C1); Cs: a lone surrogate from JSON ``"\ud800"``, which
# passes everything else and then fails the UTF-8 write, which
# ``_write_ingest_paths_env`` swallows into a silent 200; Zl/Zp: U+2028/U+2029.
_INGEST_PATH_REFUSED_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})

# compose-go's file-path test for a short-syntax volume source: anything else is a
# named Docker volume.
_DRIVE_LETTER_PATH = re.compile(r"[A-Za-z]:[\\/]")


def ingest_path_env_problem(path: str, *, index: int) -> str | None:
    """The user-facing reason ``path`` cannot reach ``.env``/Compose, or None (LUM-1019).

    Pure string rules, no filesystem access, so ``POST /settings/restart`` can apply
    them to a stored row. Callers pass the stripped path. The quote rule is the
    writer's own predicate (``host_env.value_problem``), applied to the path and to
    both ``env_root_value`` translations, so validator and writer cannot disagree
    about a value the writer will receive.
    """
    if any(unicodedata.category(c) in _INGEST_PATH_REFUSED_CATEGORIES for c in path):
        return "Indexed folder path cannot contain line breaks or other control characters."
    if "$" in path:
        return (
            "Indexed folder path cannot contain '$' (Docker Compose can read it as a "
            "variable). Move or rename the folder to a path without '$'."
        )
    written = {
        path,
        compose_ingest_binds.env_root_value(path, host_os="windows"),
        compose_ingest_binds.env_root_value(path, host_os="linux"),
    }
    if any(host_env.value_problem(v) is not None for v in written):
        return (
            "Indexed folder path cannot start with a quote mark, and neither can the "
            "folder name right after /host/. Move or rename the folder."
        )
    # Checked on the untranslated path: a ``/host/…`` path always becomes an absolute
    # path or a drive form, and the Windows translation of a Linux ``/host/cd/…``
    # would be wrongly refused.
    if index == 0 and not (path[:1] in ("/", ".", "~", "\\") or _DRIVE_LETTER_PATH.match(path)):
        return (
            "The primary indexed folder must be a full folder path (starting with /, ./, "
            "~ or a drive letter such as C:/). Docker Compose reads a bare name such as "
            "'caddy_data' as a Docker volume."
        )
    return None


def validate_ingest_path_entry(path: str, *, index: int) -> None:
    """Raise ValueError with a user-facing message when a path is invalid."""
    stripped = path.strip()
    if not stripped:
        raise ValueError("Ingest path cannot be empty")
    problem = ingest_path_env_problem(stripped, index=index)
    if problem:
        raise ValueError(problem)
    if " " in stripped:
        raise ValueError(
            "Indexed folder path cannot contain spaces (Docker Compose limitation). "
            "Move or rename the folder to a path without spaces."
        )
    if ".." in Path(stripped).parts:
        raise ValueError("Ingest path cannot contain '..' components")
    if stripped in _FORBIDDEN_INGEST_PATHS:
        raise ValueError(f"Ingest path {stripped!r} is not allowed")

    if index == 0:
        container_path = host_ingest_path_to_container_index0(stripped)
        if not resolved_path_under_prefix(container_path):
            raise ValueError(
                f"Primary ingest path must resolve under allowed prefix(es) "
                f"{get_ingest_paths_allowed_prefixes()!r} inside the container "
                f"(got container path {container_path!r})"
            )
        return

    allowed = host_ingest_allowed_prefixes()
    if not resolved_path_under_prefix(stripped, allowed):
        if stripped.startswith("/host/") and not Path("/host").exists():
            raise ValueError(
                "Host browse mount not available. Copy docker-compose.override.yml.<os> "
                "to docker-compose.override.yml and restart the stack, then pick the folder again."
            )
        raise ValueError(
            f"Ingest path must be under allowed prefix(es) {allowed!r} (got {stripped!r})"
        )
    if not Path(stripped).is_dir():
        raise ValueError(
            f"Ingest path {stripped!r} is not an existing directory inside the orchestrator"
        )


def build_ingest_paths_env_lists(stored_paths: list[str]) -> tuple[list[str], list[str]]:
    """Return (host_paths_for_env, container_paths_for_env) from a stored ingest_paths list."""
    if not stored_paths:
        return [], []
    host_paths = list(stored_paths)
    container_paths = [host_ingest_path_to_container(i, p) for i, p in enumerate(stored_paths)]
    return host_paths, container_paths


def get_inbox_mode() -> InboxMode:
    """``LUMOGIS_INBOX_MODE``: ``event`` | ``poll`` | ``off``; invalid values → ``off``."""
    raw = os.environ.get("LUMOGIS_INBOX_MODE", "event").strip().lower()
    if raw in ("event", "poll", "off"):
        return raw  # type: ignore[return-value]
    _log.error("Invalid LUMOGIS_INBOX_MODE=%r — coercing to off", raw)
    return "off"


def get_inbox_stability_delay_ms() -> int:
    return _safe_int_env("LUMOGIS_INBOX_STABILITY_DELAY_MS", 1500, minimum=100)


def get_inbox_poll_interval_s() -> int:
    return _safe_int_env("LUMOGIS_INBOX_POLL_INTERVAL_S", 10, minimum=5)


def get_inbox_max_file_bytes() -> int:
    mb = _safe_int_env("LUMOGIS_INBOX_MAX_FILE_MB", 200, minimum=1)
    return mb * 1024 * 1024


def get_inbox_owner_user_id() -> str:
    return _owner_from_env("INBOX_OWNER_USER_ID") or ""


def _owner_from_env(name: str) -> str | None:
    """The owner user id in env var ``name``, or ``None`` when it is not set.

    ``default`` was the only user of an install without sign-in. Nobody can sign
    in as it any more (LUM-31), so documents filed under it would be invisible:
    it stands for the first admin, or for no owner (``""``) before one exists.
    """
    explicit = os.environ.get(name, "").strip()
    if not explicit:
        return None
    from auth import auth_enabled

    if explicit != "default" or not auth_enabled():
        return explicit
    from services.users import first_admin_id

    return first_admin_id() or ""


def ensure_inbox_directory() -> bool:
    """Create inbox directory once at startup when mode ≠ ``off`` and owner is set."""
    path = get_inbox_path()
    try:
        path.mkdir(parents=True, exist_ok=True)
        return True
    except OSError as exc:
        _log.warning("Could not create inbox directory %s: %s", path, exc)
        return False


# ---------------------------------------------------------------------------
# LUM-124 — memory-as-hint (retrieved context framing)
# ---------------------------------------------------------------------------

_correction_placeholder_invalid_warned: bool = False


def get_memory_hint_enabled() -> bool:
    """When true, the per-request chat system note reminds the model that what Lumogis looked
    up may be out of date."""
    raw = os.environ.get("LUMOGIS_MEMORY_HINT_ENABLED")
    if raw is None or str(raw).strip() == "":
        return True
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def get_memory_correction_placeholder_enabled() -> bool:
    """Strict truthy for LUMOGIS_MEMORY_CORRECTION_PLACEHOLDER (1/true/yes/on only)."""
    global _correction_placeholder_invalid_warned
    raw = os.environ.get("LUMOGIS_MEMORY_CORRECTION_PLACEHOLDER")
    if raw is None or str(raw).strip() == "":
        return False
    s = str(raw).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s and not _correction_placeholder_invalid_warned:
        _log.warning(
            "Invalid LUMOGIS_MEMORY_CORRECTION_PLACEHOLDER=%r — treating as false",
            raw,
        )
        _correction_placeholder_invalid_warned = True
    return False


def get_context_max_edges() -> int:
    """Max RELATES_TO neighbours listed per entity in CONTEXT_BUILDING (default 5)."""
    return _safe_int_env("LUMOGIS_CONTEXT_MAX_EDGES", 5, minimum=1)


def get_graph_max_cooccurrence_pairs() -> int:
    """Maximum RELATES_TO edge writes per ingestion event (write amplification cap).

    DB key: graph_max_cooccurrence_pairs. Env fallback: GRAPH_MAX_COOCCURRENCE_PAIRS (100).
    """
    raw = _get_setting(
        "graph_max_cooccurrence_pairs",
        os.environ.get("GRAPH_MAX_COOCCURRENCE_PAIRS", "100"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 100


# ---------------------------------------------------------------------------
# Orphan GC mass-delete guard (LUM-952). Mirrored in the other config module
# (orchestrator/config.py <-> services/lumogis-graph/config.py): Core runs the
# graph reconcile in-process with its own config, so both must define these.
# ---------------------------------------------------------------------------


def _gc_env_number(name: str, default, cast, *, minimum):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except (ValueError, TypeError):
        _log.warning("%s=%r is not a number — using %s", name, raw, default)
        return default
    if value < minimum:
        _log.warning("%s=%r is below %s — using %s", name, raw, minimum, default)
        return default
    return value


def get_gc_max_orphans() -> int:
    """Refuse a GC pass that would delete more personal orphans than this (default 500)."""
    return _gc_env_number("GRAPH_GC_MAX_ORPHANS", 500, int, minimum=0)


def get_gc_max_orphan_ratio() -> float:
    """Refuse when personal orphans exceed this share of personal nodes scanned (default 0.20)."""
    return _gc_env_number("GRAPH_GC_MAX_ORPHAN_RATIO", 0.20, float, minimum=0.0)


def get_gc_min_orphans_for_ratio() -> int:
    """The ratio rule applies only from this many personal orphans (default 25)."""
    return _gc_env_number("GRAPH_GC_MIN_ORPHANS_FOR_RATIO", 25, int, minimum=0)


def get_decay_half_life_relates_to() -> int:
    """Days until a RELATES_TO edge weight halves (temporal decay).

    DB key: decay_half_life_relates_to. Env fallback: DECAY_HALF_LIFE_RELATES_TO (365).
    """
    raw = _get_setting(
        "decay_half_life_relates_to",
        os.environ.get("DECAY_HALF_LIFE_RELATES_TO", "365"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 365


def get_decay_half_life_mentions() -> int:
    """Days until a MENTIONS edge weight halves (temporal decay).

    DB key: decay_half_life_mentions. Env fallback: DECAY_HALF_LIFE_MENTIONS (180).
    """
    raw = _get_setting(
        "decay_half_life_mentions",
        os.environ.get("DECAY_HALF_LIFE_MENTIONS", "180"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 180


def get_decay_half_life_discussed_in() -> int:
    """Days until a DISCUSSED_IN edge weight halves (temporal decay).

    DB key: decay_half_life_discussed_in. Env fallback: DECAY_HALF_LIFE_DISCUSSED_IN (30).
    """
    raw = _get_setting(
        "decay_half_life_discussed_in",
        os.environ.get("DECAY_HALF_LIFE_DISCUSSED_IN", "30"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 30


def get_dedup_cron_hour_utc() -> int:
    """Hour (UTC, 0–23) when the weekly deduplication job runs on Sundays.

    DB key: dedup_cron_hour_utc. Env fallback: DEDUP_CRON_HOUR_UTC (2).
    """
    raw = _get_setting(
        "dedup_cron_hour_utc",
        os.environ.get("DEDUP_CRON_HOUR_UTC", "2"),
    )
    try:
        return int(raw)
    except (ValueError, TypeError):
        return 2


# ---------------------------------------------------------------------------
# Ecosystem plumbing — out-of-process capability services (Area 2)
# ---------------------------------------------------------------------------


def get_capability_service_urls() -> list[str]:
    """Parse CAPABILITY_SERVICE_URLS env var into a clean list of base URLs.

    Comma-separated. Whitespace is stripped, empty entries are dropped.
    Returns [] when the env var is unset or empty so callers can short-circuit.
    """
    raw = os.environ.get("CAPABILITY_SERVICE_URLS", "")
    return [u.strip() for u in raw.split(",") if u.strip()]


def get_capability_registry():
    """Return the shared CapabilityRegistry singleton.

    Discovery is driven from main.py lifespan (startup) and an APScheduler
    job (5-minute refresh). The registry itself does not initiate discovery.
    """
    if "capability_registry" not in _instances:
        from services.capability_registry import CapabilityRegistry

        _instances["capability_registry"] = CapabilityRegistry()
        _log.info("CapabilityRegistry created")
    return _instances["capability_registry"]


def get_tool_catalog_enabled() -> bool:
    """If true, :mod:`loop` may append OOP capability tool schemas and dispatch them.

    Default **true** when unset. Set ``LUMOGIS_TOOL_CATALOG_ENABLED=false`` (or ``0`` / ``no``)
    to opt out explicitly. Truthy tokens: ``1`` / ``true`` / ``yes``. Not cached so tests can
    toggle env in-process.
    """
    raw = os.environ.get("LUMOGIS_TOOL_CATALOG_ENABLED", "").strip().lower()
    if raw == "":
        return True
    return raw in ("1", "true", "yes")


_uncontained_flag_warned_once: bool = False


def get_allow_uncontained_community_capabilities() -> bool:
    """Deprecated pre-LUM-618 escape hatch for uncontained community dispatch.

    Default **false**: a community (untrusted) OOP capability is refused dispatch
    unless it is positively network-contained (LUM-618: id in
    ``contained_capabilities.txt``, verified by compose-policy Pass C). This flag
    is the **deprecated** blunt override that predates per-capability containment;
    when truthy it allows *any* community capability to dispatch uncontained. It
    is retained for back-compat and for native (non-Docker) deployments that
    cannot get container-network containment. Prefer per-capability containment.
    Emits a one-time warning when set. Not cached so tests can toggle env
    in-process.
    """
    global _uncontained_flag_warned_once
    raw = os.environ.get("LUMOGIS_ALLOW_UNCONTAINED_COMMUNITY_CAPABILITIES", "").strip().lower()
    enabled = raw in ("1", "true", "yes")
    if enabled and not _uncontained_flag_warned_once:
        _uncontained_flag_warned_once = True
        _log.warning(
            "LUMOGIS_ALLOW_UNCONTAINED_COMMUNITY_CAPABILITIES is a deprecated "
            "pre-LUM-618 escape hatch that allows ANY community capability to "
            "dispatch uncontained; prefer per-capability containment "
            "(contained_capabilities.txt + the egress overlay). This override "
            "will be removed once containment is the only supported path."
        )
    return enabled


# ---------------------------------------------------------------------------
# Speech-to-text (STT‑1 foundation — port + fake adapter; STT‑2 = faster-whisper)
# ---------------------------------------------------------------------------

_stt_warned_invalid_debug_once: bool = False

_SINGLE_LABEL_HOST = re.compile(r"^[A-Za-z0-9.-]+$")


def _stt_optional_nonnegative_int_env(var: str, default_str: str) -> int:
    """Positive integer; empty ⇒ *default_str*."""
    raw = os.environ.get(var)
    val = raw.strip() if isinstance(raw, str) else ""
    val_u = default_str if val == "" else val
    try:
        n = int(val_u)
    except (TypeError, ValueError):
        _log.error("Invalid %s=%r — must be a positive integer", var, raw)
        raise RuntimeError(f"Invalid {var}: positive integer required") from None
    if n <= 0:
        _log.error("Invalid %s=%r — must be > 0", var, raw)
        raise RuntimeError(f"Invalid {var}: must be > 0")
    return n


def get_stt_timeout_sec() -> int:
    """HTTP round-trip cap for STT adapters (sidecar multipart POST), after semaphore."""
    return _stt_optional_nonnegative_int_env("STT_TIMEOUT_SEC", "300")


def get_stt_sidecar_ping_timeout_sec() -> int:
    return _stt_optional_nonnegative_int_env("STT_SIDECAR_PING_TIMEOUT_SEC", "3")


# ── Web search (LUM-56) ─────────────────────────────────────────────────────
# Optional and off by default: ``WEB_SEARCH_SEARXNG_URL`` is written only by the
# admin's turn-on in Settings → Web search (or by an operator in ``.env``).


def get_web_search_provider():
    """Return the SearXNG web search adapter, or ``None`` when web search is off.

    ``None`` when ``WEB_SEARCH_SEARXNG_URL`` is unset or blank, or when it fails the
    outbound URL check (one warning). Cached per URL.
    """

    def make(url: str):
        from adapters.searxng_web_search import SearxngWebSearch

        return SearxngWebSearch(url)

    return _optional_part("web_search", "WEB_SEARCH_SEARXNG_URL", "web search", make)


def get_wikipedia_search():
    """Return Wikipedia's search (deep research only; web search has its own switch)."""
    if "wikipedia_search" not in _instances:
        from adapters.wikipedia_search import WikipediaSearch

        _instances["wikipedia_search"] = WikipediaSearch()
    return _instances["wikipedia_search"]


def get_text_cleaner():
    """Return the text cleaner (LUM-1124), or ``None`` when it is off.

    ``None`` when ``TEXT_CLEANER_URL`` is unset, blank or fails the outbound URL check (one
    warning). Cached per URL.
    """

    def make(url: str):
        from adapters.lumogis_cleaner import LumogisCleaner

        return LumogisCleaner(url)

    return _optional_part("text_cleaner", "TEXT_CLEANER_URL", "the text cleaner", make)


def _optional_part(name: str, env_var: str, label: str, make):
    """The adapter of an optional container whose address Turn on writes to ``env_var``."""
    url = os.environ.get(env_var, "").strip()
    if not url:
        return None
    key = f"{name}:{url}"
    if key in _instances:
        return _instances[key]
    from services.outbound_http_url import validate_outbound_connector_base_url

    try:
        validate_outbound_connector_base_url(url)
    except ValueError as exc:
        warned = f"{name}_bad_url:{url}"
        if warned not in _instances:
            _instances[warned] = True
            _log.warning("%s is not usable (%s); %s stays off", env_var, exc, label)
        return None
    for stale in [k for k in _instances if k.startswith(f"{name}:")]:
        del _instances[stale]
    _instances[key] = make(url)
    return _instances[key]


def get_web_search_max_results() -> int:
    """``WEB_SEARCH_MAX_RESULTS`` — results kept per search (default 6, clamp 1..8)."""
    return _clamped_int_env("WEB_SEARCH_MAX_RESULTS", 6, 1, 8)


def get_web_search_per_member_per_minute() -> int:
    """``WEB_SEARCH_PER_MEMBER_PER_MINUTE`` — searches a member may start per minute (1..60)."""
    return _clamped_int_env("WEB_SEARCH_PER_MEMBER_PER_MINUTE", 10, 1, 60)


# ── Ollama models downloaded after Core starts (LUM-1009) ─────────────────
# Before LUM-1009 the container entrypoint pulled these before uvicorn bound, so a first
# ``docker compose up -d`` showed nothing for minutes. Core now downloads them in the
# background (``services/ollama_model_install``) and reports progress on the public setup
# status. The defaults keep the entrypoint's meaning.
DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"


def ollama_skip_wait() -> bool:
    """``OLLAMA_SKIP_WAIT=true``: no Ollama wait and no start-up download (as the entrypoint)."""
    return os.environ.get("OLLAMA_SKIP_WAIT", "") == "true"


def get_ollama_extra_models() -> list[str] | None:
    """The names in ``OLLAMA_EXTRA_MODELS``; ``None`` when the variable is unset."""
    raw = os.environ.get("OLLAMA_EXTRA_MODELS")
    if raw is None:
        return None
    return [part.strip() for part in raw.split(",") if part.strip()]


def get_ollama_startup_models() -> list[tuple[Literal["search", "chat"], str]]:
    """Models Core makes sure Ollama has, in download order: the embedder (role
    ``search``) first, then the chat models (role ``chat``).

    ``OLLAMA_EXTRA_MODELS`` unset: the standard model if there is one, else no chat model.
    Set but empty: no chat model. Set: that list, plus the standard model unless the home
    already existed (backups hold no models). Repeats are dropped.
    """
    from services import standard_model

    embedder = os.environ.get("EMBEDDING_MODEL", "").strip() or DEFAULT_EMBEDDING_MODEL
    standard = None
    if standard_model.current() is not None:
        standard = _load_models_yaml()[standard_model.GEMMA]["model"]
    extra = get_ollama_extra_models()
    if extra is None:
        chat = [standard] if standard else []
    else:
        chat = list(extra)
        choice = standard_model.choice()
        if chat and standard and choice is not None and choice.source != "existing":
            chat.append(standard)

    out: list[tuple[Literal["search", "chat"], str]] = [("search", embedder)]
    seen = {embedder}
    for name in chat:
        if name not in seen:
            seen.add(name)
            out.append(("chat", name))
    return out


STT_DEFAULT_MODEL = "Systran/faster-whisper-small.en"


def get_stt_model() -> str:
    """Speech model id. Default is a Speaches model id (a short name such as ``base``
    is not one: Speaches 0.8 rejects it, LUM-995)."""
    raw = os.environ.get("STT_MODEL", STT_DEFAULT_MODEL).strip()
    return raw if raw else STT_DEFAULT_MODEL


def get_stt_language() -> str | None:
    """Optional default transcription language hint when the HTTP caller omits ``language``."""
    raw = (os.environ.get("STT_LANGUAGE") or "").strip()
    return raw if raw else None


def _parse_bool_stt_allow_remote(raw: str | None, var: str) -> bool:
    if raw is None or raw.strip() == "":
        return False
    v = raw.strip().lower()
    if v in ("true", "1", "yes", "on"):
        return True
    if v in ("false", "0", "no", "off"):
        return False
    _log.error("Invalid %s=%r — must be true or false", var, raw)
    raise RuntimeError(f"Invalid {var}: expected true or false") from None


def get_stt_sidecar_allow_remote() -> bool:
    return _parse_bool_stt_allow_remote(
        os.environ.get("STT_SIDECAR_ALLOW_REMOTE"),
        "STT_SIDECAR_ALLOW_REMOTE",
    )


def _validate_stt_path_fragment(env_name: str, raw: str, default_when_empty: str) -> str:
    val = raw.strip() if isinstance(raw, str) else ""
    p = default_when_empty if val == "" else val
    if not p.startswith("/"):
        _log.error("Invalid %s=%r — path must start with /", env_name, raw)
        raise RuntimeError(f"Invalid {env_name}: path must start with /") from None
    if ".." in p or "?" in p or "#" in p:
        _log.error("Invalid %s=%r — forbidden path/query/fragment pattern", env_name, raw)
        raise RuntimeError(f"Invalid {env_name}: path shape not allowed") from None
    return p


def get_stt_sidecar_health_path() -> str:
    return _validate_stt_path_fragment(
        "STT_SIDECAR_HEALTH_PATH",
        os.environ.get("STT_SIDECAR_HEALTH_PATH", ""),
        "/health",
    )


def get_stt_sidecar_transcribe_path() -> str:
    return _validate_stt_path_fragment(
        "STT_SIDECAR_TRANSCRIBE_PATH",
        os.environ.get("STT_SIDECAR_TRANSCRIBE_PATH", ""),
        "/v1/audio/transcriptions",
    )


def _stt_sidecar_host_allowed(
    host: str,
    *,
    allow_remote: bool,
    env_name: str = "STT_SIDECAR_URL",
    allow_remote_env: str | None = "STT_SIDECAR_ALLOW_REMOTE",
) -> bool:
    """Lexical host policy for a speech sidecar URL.

    ``allow_remote_env=None`` means the caller has no override (text-to-speech): the
    helper then logs nothing itself, the caller reports through its own once-only logger
    (``_tts_config_error_once``) and never writes the value.
    """
    hn = host.strip().lower()
    if allow_remote:
        return True
    if hn == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
        # IPv4-mapped IPv6 (e.g. ::ffff:8.8.8.8) must be classified by the embedded
        # v4 address; otherwise public v4 reachable only via v6 literal bypasses the
        # allowlist when STT_SIDECAR_ALLOW_REMOTE is false.
        embedded = getattr(addr, "ipv4_mapped", None)
        if embedded is not None:
            addr = embedded
        if addr.is_loopback or addr.is_private or addr.is_link_local:
            return True
        if allow_remote_env is not None:
            _log.error(
                "Rejected %s host=%r — public IPs require %s",
                env_name,
                host,
                allow_remote_env,
            )
        return False
    except ValueError:
        pass
    if "." not in hn and _SINGLE_LABEL_HOST.match(host):
        return True
    if allow_remote_env is not None:
        _log.error(
            "Rejected %s hostname=%r — multi-label DNS hosts require %s",
            env_name,
            host,
            allow_remote_env,
        )
    return False


def _normalize_sidecar_base_url(
    raw: str,
    *,
    env_name: str,
    allow_remote: bool,
    allow_remote_env: str | None,
    path_hint: str,
) -> str:
    """Validate a speech sidecar base URL — origin only; no trailing slash.

    The ERROR lines name the variable, the reason and the host only: never *raw*, which
    can carry a password. With ``allow_remote_env=None`` (text-to-speech) the helper logs
    nothing; ``RuntimeError`` messages then start with the variable name.
    """
    quiet = allow_remote_env is None

    def _fail(reason: str, msg: str) -> RuntimeError:
        if not quiet:
            _log.error("Invalid %s (%s)", env_name, reason)
        return RuntimeError(msg)

    v = raw.strip()
    if not v:
        raise RuntimeError(f"{env_name} is required")
    parsed = urlparse(v)
    if parsed.scheme not in ("http", "https"):
        raise _fail("scheme", f"{env_name} must use http:// or https://") from None
    if parsed.username is not None or parsed.password is not None:
        raise _fail("credentials forbidden", f"{env_name} must not include credentials") from None
    if parsed.params or parsed.query or parsed.fragment:
        raise _fail(
            "query/fragment/params forbidden", f"{env_name} must not contain query or fragment"
        ) from None
    hostport = parsed.netloc.strip()
    if not hostport:
        raise RuntimeError(f"{env_name} must include host")
    hostname = parsed.hostname or ""
    if not hostname:
        raise RuntimeError(f"{env_name} must include host")
    raw_path = parsed.path or ""
    if raw_path not in ("", "/"):
        raise _fail(
            "base URL path must be empty",
            f"{env_name} must not contain a base path segment{path_hint}",
        ) from None

    allowed = _stt_sidecar_host_allowed(
        hostname,
        allow_remote=allow_remote,
        env_name=env_name,
        allow_remote_env=allow_remote_env,
    )
    if not allowed:
        if quiet:
            raise RuntimeError(f"{env_name}: remote hosts are not allowed for text-to-speech")
        raise RuntimeError(f"{env_name} host denied under {allow_remote_env} setting")

    # Canonicalize: preserve scheme, hostname, netloc (with port).
    canon = urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))
    return canon.rstrip("/")


def normalize_stt_sidecar_base_url(raw: str) -> str:
    """Validate ``STT_SIDECAR_URL`` — base origin only; return URL with no trailing slash."""
    if not raw.strip():
        raise RuntimeError("STT_SIDECAR_URL is required when STT_BACKEND=whisper_sidecar")
    return _normalize_sidecar_base_url(
        raw,
        env_name="STT_SIDECAR_URL",
        allow_remote=get_stt_sidecar_allow_remote(),
        allow_remote_env="STT_SIDECAR_ALLOW_REMOTE",
        path_hint=" — use STT_SIDECAR_HEALTH_PATH and STT_SIDECAR_TRANSCRIBE_PATH",
    )


def get_stt_sidecar_api_key() -> str | None:
    v = os.environ.get("STT_SIDECAR_API_KEY", "").strip()
    return v if v else None


def get_stt_backend() -> Literal["none", "fake_stt", "whisper_sidecar"]:
    """Exact (case-sensitive) ``STT_BACKEND``. Raises ``RuntimeError`` when invalid/reserved."""

    raw = os.environ.get("STT_BACKEND")
    if raw is None or str(raw).strip() == "":
        return "none"
    val = str(raw).strip()
    if val == "none":
        return "none"
    if val == "fake_stt":
        return "fake_stt"
    if val == "whisper_sidecar":
        return "whisper_sidecar"
    if val == "faster_whisper":
        _log.error("STT_BACKEND=faster_whisper is not implemented in this build")
        raise RuntimeError("faster_whisper backend is not implemented in this build")
    _log.error(
        "Invalid STT_BACKEND=%r — must be one of none, fake_stt, whisper_sidecar, faster_whisper",
        val,
    )
    raise RuntimeError(f"Invalid STT_BACKEND: {val!r}")


def _stt_positive_int(var: str, default: str) -> int:
    raw = os.environ.get(var)
    val = raw.strip() if isinstance(raw, str) else ""
    val = default if val == "" else val
    try:
        n = int(val)
    except (TypeError, ValueError):
        _log.error("Invalid %s=%r — must be a positive integer", var, raw)
        raise RuntimeError(f"Invalid {var}: positive integer required") from None
    if n <= 0:
        _log.error("Invalid %s=%r — must be > 0", var, raw)
        raise RuntimeError(f"Invalid {var}: must be > 0")
    return n


def get_stt_model_install_timeout_sec() -> int:
    """Read timeout of the blocking model-install call to the sidecar (LUM-995)."""
    return _stt_positive_int("STT_MODEL_INSTALL_TIMEOUT_SEC", "900")


def get_stt_max_audio_bytes() -> int:
    return _stt_positive_int("STT_MAX_AUDIO_BYTES", "26214400")


def get_stt_max_duration_sec() -> int:
    return _stt_positive_int("STT_MAX_DURATION_SEC", "600")


def parse_stt_debug_log_transcript() -> bool:
    """Strict bool for transcript debug logging — invalid ⇒ False + WARNING once."""
    global _stt_warned_invalid_debug_once
    raw = (os.environ.get("STT_DEBUG_LOG_TRANSCRIPT") or "false").strip().lower()
    if raw in ("", "false", "0", "no"):
        return False
    if raw in ("true", "1", "yes"):
        return True
    if not _stt_warned_invalid_debug_once:
        _log.warning(
            "Invalid STT_DEBUG_LOG_TRANSCRIPT=%r — defaulting to false",
            os.environ.get("STT_DEBUG_LOG_TRANSCRIPT"),
        )
        _stt_warned_invalid_debug_once = True
    return False


def get_speech_to_text():
    """Return wired STT adapter or ``None`` when ``STT_BACKEND=none``.

    Lazy-loads adapters only for active backends — ``services`` callers use this
    accessor and never import ``adapters`` directly.
    """
    bk = get_stt_backend()
    if bk == "none":
        return None

    key = f"speech_to_text:{bk}"
    if key in _instances:
        return _instances[key]  # type: ignore[no-any-return]

    if bk == "fake_stt":
        from adapters.fake_stt import FakeSpeechToTextAdapter

        _instances[key] = FakeSpeechToTextAdapter()
        _log.info("SpeechToText adapter resolved: FakeSpeechToTextAdapter (fake_stt)")
        return _instances[key]  # type: ignore[no-any-return]

    if bk == "whisper_sidecar":
        from adapters.whisper_sidecar_stt import WhisperSidecarSpeechToTextAdapter

        raw_url = os.environ.get("STT_SIDECAR_URL", "")
        base_url = normalize_stt_sidecar_base_url(raw_url)
        _instances[key] = WhisperSidecarSpeechToTextAdapter(
            base_url=base_url,
            health_path=get_stt_sidecar_health_path(),
            transcribe_path=get_stt_sidecar_transcribe_path(),
            http_timeout_sec=get_stt_timeout_sec(),
            ping_timeout_sec=get_stt_sidecar_ping_timeout_sec(),
            api_key=get_stt_sidecar_api_key(),
            install_timeout_sec=get_stt_model_install_timeout_sec(),
        )
        _log.info("SpeechToText adapter resolved: WhisperSidecarSpeechToTextAdapter")
        return _instances[key]  # type: ignore[no-any-return]

    raise RuntimeError(f"Internal STT wiring error for backend={bk!r}")


# ---------------------------------------------------------------------------
# Text-to-speech (LUM-1042 — spoken answers; the same Speaches container as STT)
# ---------------------------------------------------------------------------

TTS_DEFAULT_MODEL = "speaches-ai/Kokoro-82M-v1.0-ONNX"
_TTS_DEFAULT_VOICE = "af_heart"
_TTS_VOICE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_TTS_MAX_CHARS_CAP = 4000

# Every TTS getter raises ``RuntimeError`` whose message starts with the variable name and
# carries no value, and logs nothing. The one logger is ``_tts_config_error_once``: a bad
# ``TTS_*`` setting switches the home voice off (one ERROR per process per variable), it
# does not stop Core (LUM-1042 D-F).
_tts_config_errors_logged: set[str] = set()
_tts_config_errors_lock = threading.Lock()


def _tts_config_error_once(env_name: str) -> None:
    """Log ``event=tts_config_invalid env=<NAME>`` once per process per variable."""
    with _tts_config_errors_lock:
        if env_name in _tts_config_errors_logged:
            return
        _tts_config_errors_logged.add(env_name)
    _log.error("event=tts_config_invalid env=%s", env_name)


def tts_config_error_env(exc: BaseException) -> str:
    """The variable name a TTS getter's ``RuntimeError`` leads with."""
    # The first variable-looking word ("Invalid STT_SIDECAR_HEALTH_PATH: …" leads with "Invalid").
    m = re.search(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b", str(exc.args[0]) if exc.args else "")
    return m.group(0) if m else "TTS_BACKEND"


def _reset_for_tests() -> None:
    """Clear module memos tests must not share (the once-only TTS config log)."""
    with _tts_config_errors_lock:
        _tts_config_errors_logged.clear()
    _old_model_names.clear()


def get_tts_backend() -> Literal["none", "fake_tts", "speaches"]:
    """Exact (case-sensitive) ``TTS_BACKEND``; unset ⇒ ``none``. Invalid ⇒ ``RuntimeError``."""
    raw = os.environ.get("TTS_BACKEND")
    val = raw.strip() if isinstance(raw, str) else ""
    if val in ("", "none"):
        return "none"
    if val == "fake_tts":
        return "fake_tts"
    if val == "speaches":
        return "speaches"
    raise RuntimeError("TTS_BACKEND: invalid")


def get_tts_model() -> str:
    raw = os.environ.get("TTS_MODEL", "").strip()
    return raw if raw else TTS_DEFAULT_MODEL


def get_tts_voice() -> str:
    raw = os.environ.get("TTS_VOICE", "").strip()
    val = raw if raw else _TTS_DEFAULT_VOICE
    if not _TTS_VOICE_RE.match(val):
        raise RuntimeError("TTS_VOICE: invalid")
    return val


def _tts_positive_int(var: str, default: str) -> int:
    raw = os.environ.get(var, "").strip() or default
    try:
        n = int(raw)
    except (TypeError, ValueError):
        raise RuntimeError(f"{var}: positive integer required") from None
    if n <= 0:
        raise RuntimeError(f"{var}: must be > 0")
    return n


def get_tts_max_chars() -> int:
    return min(_tts_positive_int("TTS_MAX_CHARS", "600"), _TTS_MAX_CHARS_CAP)


def get_tts_timeout_sec() -> int:
    return _tts_positive_int("TTS_TIMEOUT_SEC", "30")


def get_tts_sidecar_base_url() -> str:
    """``TTS_SIDECAR_URL``, else ``STT_SIDECAR_URL`` (the same container).

    LAN hosts only, with **no** remote override: a public host is refused even when
    ``STT_SIDECAR_ALLOW_REMOTE=true`` (the policy is lexical; see the ADR).
    """
    raw = os.environ.get("TTS_SIDECAR_URL", "").strip()
    env_name = "TTS_SIDECAR_URL"
    if not raw:
        raw = os.environ.get("STT_SIDECAR_URL", "").strip()
    if not raw:
        raise RuntimeError("TTS_SIDECAR_URL is required when TTS_BACKEND=speaches")
    return _normalize_sidecar_base_url(
        raw,
        env_name=env_name,
        allow_remote=False,
        allow_remote_env=None,
        path_hint="",
    )


def get_text_to_speech():
    """Return wired TTS adapter or ``None`` when ``TTS_BACKEND=none``.

    Lazy-loads adapters only for active backends — ``services`` callers use this
    accessor and never import ``adapters`` directly.
    """
    bk = get_tts_backend()
    if bk == "none":
        return None

    key = f"text_to_speech:{bk}"
    if key in _instances:
        return _instances[key]  # type: ignore[no-any-return]

    if bk == "fake_tts":
        from adapters.fake_tts import FakeTextToSpeechAdapter

        _instances[key] = FakeTextToSpeechAdapter()
        _log.info("TextToSpeech adapter resolved: FakeTextToSpeechAdapter (fake_tts)")
        return _instances[key]  # type: ignore[no-any-return]

    if bk == "speaches":
        from adapters.speaches_tts import SpeachesTextToSpeechAdapter

        _instances[key] = SpeachesTextToSpeechAdapter(
            base_url=get_tts_sidecar_base_url(),
            health_path=get_stt_sidecar_health_path(),
            model=get_tts_model(),
            voice=get_tts_voice(),
            timeout_sec=get_tts_timeout_sec(),
            ping_timeout_sec=get_stt_sidecar_ping_timeout_sec(),
            api_key=get_stt_sidecar_api_key(),
            install_timeout_sec=get_stt_model_install_timeout_sec(),
        )
        _log.info("TextToSpeech adapter resolved: SpeachesTextToSpeechAdapter")
        return _instances[key]  # type: ignore[no-any-return]

    raise RuntimeError(f"Internal TTS wiring error for backend={bk!r}")


def get_capability_bearer_for_service(service_id: str) -> str | None:
    """Per-service POST bearer for out-of-process ``/tools/*`` calls (optional).

    Env key: ``LUMOGIS_CAPABILITY_BEARER_<UPPER_SANITIZED_ID>`` where
    non-alphanumerics are replaced with ``_`` (e.g. ``com.example.svc`` →
    ``LUMOGIS_CAPABILITY_BEARER_COM_EXAMPLE_SVC``). When unset, generic OOP
    tools are not added to the LLM list (fail-closed) unless a future
    manifest adds explicit auth.
    """
    if not service_id or not str(service_id).strip():
        return None
    safe = "".join(c if c.isalnum() else "_" for c in str(service_id)).upper()[:120]
    v = os.environ.get(f"LUMOGIS_CAPABILITY_BEARER_{safe}", "").strip()
    return v or None


# ---------------------------------------------------------------------------
# Graph mode — selects how the knowledge graph is wired into Core
# ---------------------------------------------------------------------------

_VALID_GRAPH_MODES = {"inprocess", "service", "disabled"}


@cache
def _cached_validated_graph_mode_from_env() -> str:
    """Read and validate GRAPH_MODE from the environment (no effective override)."""
    raw_display = os.environ.get("GRAPH_MODE", "disabled").strip()
    token = raw_display.lower()
    if token not in _VALID_GRAPH_MODES:
        _log.warning(
            "GRAPH_MODE=%r is not one of %s — falling back to %r",
            raw_display,
            sorted(_VALID_GRAPH_MODES),
            "disabled",
            extra={
                "event": "graph_mode_fallback",
                "requested_mode": raw_display,
                "effective_mode": "disabled",
                "reason": "invalid_graph_mode_env",
            },
        )
        return "disabled"
    return token


def read_graph_mode_from_env() -> str:
    """Return validated GRAPH_MODE from the environment for lifespan wiring.

    Ignores :func:`set_effective_graph_mode_for_process`; use before publishing
    the effective mode after :func:`main._wire_graph_mode_handlers`.
    """
    return _cached_validated_graph_mode_from_env()


def set_effective_graph_mode_for_process(mode: str | None) -> None:
    """Publish Core's resolved graph mode so :func:`get_graph_mode` matches wiring.

    Call exactly once per process after graph handlers are wired. Pass ``None``
    in tests to drop the override; pair with :func:`clear_graph_mode_env_cache`
    when tests mutate ``GRAPH_MODE``.
    """
    global _effective_graph_mode
    prev = _effective_graph_mode
    _effective_graph_mode = mode
    if prev != mode:
        _cached_validated_graph_mode_from_env.cache_clear()


def clear_graph_mode_env_cache() -> None:
    """Clear the env-based GRAPH_MODE cache (test harness / env mutation)."""
    _cached_validated_graph_mode_from_env.cache_clear()


def get_graph_mode() -> str:
    """Return the effective GRAPH_MODE after lifespan publish.

    Defaults to ``disabled`` when ``GRAPH_MODE`` is unset. Unknown env values map
    to ``disabled`` with a structured WARNING. After startup, reflects the mode
    returned from :func:`main._wire_graph_mode_handlers` (may differ from raw
    env when the optional graph service or in-process plugin pieces are absent).
    """
    if _effective_graph_mode is not None:
        return _effective_graph_mode
    return _cached_validated_graph_mode_from_env()


def get_kg_service_url() -> str:
    """Return the base URL of the external lumogis-graph service.

    Used by Core's `graph_webhook_dispatcher` and the `query_graph` proxy
    ToolSpec when `GRAPH_MODE=service`. Defaults to the in-cluster service
    name `http://lumogis-graph:8001` (matches the docker-compose.graph.yml
    overlay). Trailing slashes are stripped so callers can safely append paths.

    Not cached — operators may rotate the URL via .env + container restart;
    repeat env reads here cost nothing meaningful versus the HTTP call that
    follows.
    """
    raw = os.environ.get("KG_SERVICE_URL", "http://lumogis-graph:8001").strip()
    return raw.rstrip("/")


def get_kg_webhook_secret() -> str | None:
    """Return the bearer token shared between Core and the KG service, or None.

    `None` means "no shared secret configured". Behaviour:
      - Core: omits the `Authorization` header on outbound webhook/context calls.
      - KG:   accepts unauthenticated calls iff `KG_ALLOW_INSECURE_WEBHOOKS=true`,
              else returns 503 (see services/lumogis-graph/routes/webhook.py).

    Whitespace is stripped; empty strings collapse to None so an
    accidentally-blank `GRAPH_WEBHOOK_SECRET=` line in .env is treated the
    same as the variable being absent.

    The ``query_graph`` HTTP proxy path (:func:`get_graph_proxy_require_service_bearer`)
    applies a **stricter** gate: it fail-closes outbound calls without a
    configured secret unless the operator sets
    ``LUMOGIS_GRAPH_PROXY_ALLOW_INSECURE_MISSING_SECRET``. Other Core readers
    of this secret (e.g. graph webhook dispatcher) keep their historical
    contract unchanged.
    """
    raw = os.environ.get("GRAPH_WEBHOOK_SECRET", "").strip()
    return raw or None


def get_graph_proxy_require_service_bearer() -> bool:
    """Return whether Core requires ``GRAPH_WEBHOOK_SECRET`` before HTTP to KG ``query_graph``.

    Used by :func:`services.graph_query_proxy.graph_query_tool_proxy_call`
    when ``GRAPH_MODE=service``. Implements the posture matrix::

        secret present (any legacy opt-in env) → True (send bearer when configured)
        no secret + no explicit Core opt-in → True (fail-closed: no TCP)
        no secret + Core opt-in ``1``/``true``/``yes`` → False (legacy POST parity)

    The opt-in env is evaluated **only** on Core — it does **not** mirror
    ``KG_ALLOW_INSECURE_WEBHOOKS`` from the KG service process.
    """
    secret_present = bool(get_kg_webhook_secret())
    raw = os.environ.get("LUMOGIS_GRAPH_PROXY_ALLOW_INSECURE_MISSING_SECRET", "")
    allow_legacy = raw.strip().lower() in ("1", "true", "yes")
    if secret_present:
        return True
    if allow_legacy:
        return False
    return True


def shutdown() -> None:
    """Close connections and release resources."""
    global _effective_graph_mode, _graph_store_import_warning_emitted

    store = _instances.get("metadata_store")
    if store and hasattr(store, "close"):
        store.close()  # type: ignore[union-attr]
    _instances.clear()
    _effective_graph_mode = None
    _graph_store_import_warning_emitted = False
    _cached_validated_graph_mode_from_env.cache_clear()
    _log.info("Config shutdown: all adapter instances released")


# ---------------------------------------------------------------------------
# Connector credentials change-listener wiring.
#
# Plan ``llm_provider_keys_per_user_migration`` Pass 2.5: when a user
# PUTs/DELETEs an ``llm_*`` row through any path (user-facing route,
# admin-on-behalf route, or the migration script), the substrate fires
# this listener so we can drop that user's cached cloud adapters.
#
# Import-cycle safety: ``services.connector_credentials`` does
# ``import config`` at top level but accesses ``config.<x>`` only
# inside function bodies, so the partial-module state at this point
# is irrelevant — the listener registration just appends a callable
# to the substrate's ``_LISTENERS`` list, which is fully initialised
# by the time control returns here.
# ---------------------------------------------------------------------------


def _on_connector_credential_change(
    *, user_id: str, connector: str, action: str, instance: str = ""
) -> None:
    """Funnel substrate change events into the per-user LLM cache invalidator.

    ``instance`` (LUM-170) is accepted (unused here — LLM connectors are
    single-instance) so the change dispatcher can pass it uniformly without a
    per-call exception fallback.
    """
    if connector.startswith("llm_"):
        invalidate_llm_cache_for_user(user_id)


def _reregister_listeners_for_tests() -> None:
    """Re-attach the change listener after a substrate reset.

    Tests that call ``services.connector_credentials.reset_listeners_for_tests()``
    use this to rewire the production listener without having to know
    the listener function's name.
    """
    from services import connector_credentials as _ccs

    _ccs.register_change_listener(_on_connector_credential_change)


def _register_credential_listeners() -> None:
    """Idempotent registration of the per-user LLM cache listener.

    Calling this twice would fire the listener twice for every change,
    so we guard with a module-level flag.
    """
    global _LISTENERS_REGISTERED
    if _LISTENERS_REGISTERED:
        return
    _reregister_listeners_for_tests()
    _LISTENERS_REGISTERED = True


_LISTENERS_REGISTERED: bool = False
_register_credential_listeners()
