# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Helpers for interacting with the local Ollama daemon and the public model catalog."""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

import httpx

_log = logging.getLogger(__name__)

_OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434")


def _resolve_catalog_path() -> Path:
    """Resolve the fallback catalog, preferring bind mount, then image baked-in copy."""
    override = os.environ.get("OLLAMA_CATALOG_FALLBACK")
    if override:
        return Path(override)
    candidates = [
        Path(__file__).parent / "config" / "ollama_catalog_fallback.json",
        Path("/opt/lumogis/config/ollama_catalog_fallback.json"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return candidates[0]


_FALLBACK_CATALOG_PATH = _resolve_catalog_path()

# Public registry — we only show the top-N curated models
_CATALOG_URL = "https://ollama.com/api/tags"


# ---------------------------------------------------------------------------
# Local Ollama helpers
# ---------------------------------------------------------------------------


def installed_models(timeout: float = 5.0) -> list[dict]:
    """``/api/tags`` as Ollama lists it. Raises when Ollama does not answer."""
    r = httpx.get(f"{_OLLAMA_URL}/api/tags", timeout=timeout)
    r.raise_for_status()
    return r.json()["models"] or []


def list_local_models(timeout: float = 5.0) -> list[dict]:
    """Return models currently pulled in Ollama as a list of dicts with keys:
    name, size, parameter_size, quantization_level, modified_at.
    """
    try:
        return installed_models(timeout)
    except Exception as exc:
        _log.warning("Could not reach Ollama: %s", exc)
        return []


def loaded_vram_bytes(name: str, timeout: float = 2.0) -> int | None:
    """Graphics memory a loaded model holds (``/api/ps``); ``None`` when not loaded or unknown."""
    try:
        r = httpx.get(f"{_OLLAMA_URL}/api/ps", timeout=timeout)
        r.raise_for_status()
        for entry in r.json().get("models") or []:
            if name in (entry.get("name"), entry.get("model")):
                vram = entry.get("size_vram")
                return vram if isinstance(vram, int) else None
    except Exception as exc:  # noqa: BLE001 - a figure for one admin page
        _log.debug("could not read loaded models: %s", type(exc).__name__)
    return None


def _tagged(name: str) -> str:
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def loaded_entry(name: str, base_url: str = "", timeout: float = 2.0) -> dict | None:
    """``/api/ps``'s entry for a loaded model; ``None`` when not loaded or Ollama is away.

    ``base_url`` is the model's own (with or without ``/v1``), else ``OLLAMA_URL``.
    """
    url = str(base_url or "").rstrip("/").removesuffix("/v1")
    url = url or os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
    want = _tagged(name)
    try:
        r = httpx.get(f"{url}/api/ps", timeout=timeout)
        if not r.is_success:
            return None
        for entry in r.json().get("models") or []:
            if isinstance(entry, dict) and want in {
                _tagged(str(entry.get(k) or "")) for k in ("name", "model")
            }:
                return entry
    except Exception as exc:  # noqa: BLE001 - unreachable or an odd body
        _log.debug("could not read loaded models: %s", type(exc).__name__)
    return None


def is_loaded(name: str, base_url: str = "") -> bool:
    return loaded_entry(name, base_url) is not None


# LUM-1017: what a pulled model can do, read from ``POST /api/show`` (``capabilities`` is a
# list such as ``["completion", "vision"]``; Ollama before 0.6 omits it). Cached per model:
# ``GET /models`` asks once for every pulled model.
_CAPABILITIES_TTL_S = 600.0
_CAPABILITIES_FAILURE_TTL_S = 60.0
_UNREACHABLE_WINDOW_S = 60.0
_capabilities_cache: dict[str, tuple[float, frozenset[str]]] = {}
_capabilities_lock = threading.Lock()
# Monotonic time until which Ollama is treated as down after a connection error or a
# timeout: every uncached name then answers without a call, so a hung Ollama costs one
# timeout per minute, not one per model on every ``GET /models``.
_unreachable_until = 0.0


def clear_capabilities_cache(name: str | None = None) -> None:
    """Forget one model's cached capabilities, or everything (also ends the unreachable window)."""
    global _unreachable_until
    with _capabilities_lock:
        if name is None:
            _capabilities_cache.clear()
            _unreachable_until = 0.0
        else:
            _capabilities_cache.pop(name, None)


def show_capabilities(name: str, timeout: float = 2.0) -> frozenset[str]:
    """The capabilities Ollama reports for a pulled model; ``frozenset()`` when unknown.

    Never raises. A model Ollama does not know, an HTTP error or a reply without
    ``capabilities`` is cached as empty for 60 s. A connection error or timeout also opens
    a module-wide 60 s window in which no other uncached model is asked.
    """
    global _unreachable_until
    now = time.monotonic()
    with _capabilities_lock:
        hit = _capabilities_cache.get(name)
        if hit is not None and hit[0] > now:
            return hit[1]
        if now < _unreachable_until:
            return frozenset()
    caps: frozenset[str] = frozenset()
    ttl = _CAPABILITIES_FAILURE_TTL_S
    unreachable = False
    try:
        # ``model`` is the key from Ollama 0.5; ``name`` is the pre-0.5 spelling.
        r = httpx.post(
            f"{_OLLAMA_URL}/api/show", json={"model": name, "name": name}, timeout=timeout
        )
        r.raise_for_status()
        body = r.json()
        raw = body.get("capabilities") if isinstance(body, dict) else None
        if isinstance(raw, list):
            caps = frozenset(c for c in raw if isinstance(c, str))
            ttl = _CAPABILITIES_TTL_S
    except (httpx.ConnectError, httpx.TimeoutException) as exc:
        unreachable = True
        _log.warning("Ollama /api/show unreachable (%s)", type(exc).__name__)
    except Exception as exc:
        _log.warning("Ollama /api/show failed (%s)", type(exc).__name__)
    now = time.monotonic()
    with _capabilities_lock:
        if unreachable:
            _unreachable_until = now + _UNREACHABLE_WINDOW_S
        _capabilities_cache[name] = (now + ttl, caps)
    return caps


class OllamaUnavailable(RuntimeError):
    """Ollama answered, but not with a status the caller can act on (5xx)."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"Ollama answered HTTP {status_code}")
        self.status_code = status_code


class PullProgressEvent(TypedDict):
    status: str
    digest: str | None
    completed: int | None
    total: int | None
    progress_pct: int | None


def _pull_timeout_sec() -> float:
    raw = os.environ.get("OLLAMA_PULL_TIMEOUT_SEC", "7200").strip()
    try:
        return float(raw)
    except ValueError:
        return 7200.0


def model_present(name: str, timeout: float = 5.0) -> bool:
    """True when Ollama has ``name`` (``/api/show`` 200), False on 404 or 400.

    400 means Ollama's name parser rejects the name (a typo in ``OLLAMA_EXTRA_MODELS``): the
    model cannot be present, and the pull then fails with Ollama's own error, so the caller
    reports a failed download instead of waiting for an engine that is up (LUM-1009).
    A connection error propagates (``httpx.ConnectError`` and kin) so the caller can tell
    "unreachable" from "absent"; any other status (5xx) raises :class:`OllamaUnavailable`.
    """
    r = httpx.post(f"{_OLLAMA_URL}/api/show", json={"name": name}, timeout=timeout)
    if r.status_code == 200:
        return True
    if r.status_code in (404, 400):
        return False
    raise OllamaUnavailable(r.status_code)


def warm_up(name: str, base_url: str = "", timeout: float = 300.0) -> None:
    """Load ``name`` and let it say a few words, so the next question doesn't wait for that.

    One token is not enough: the first ones after loading are the slow ones.
    """
    url = str(base_url or "").rstrip("/").removesuffix("/v1") or _OLLAMA_URL
    r = httpx.post(
        f"{url}/api/chat",
        json={
            "model": name,
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": False,
            "options": {"num_predict": 8},
        },
        timeout=timeout,
    )
    r.raise_for_status()


def iter_pull_progress(
    name: str, timeout: float | None = None, *, read_timeout: float | None = None
) -> Iterator[PullProgressEvent]:
    """Stream Ollama pull NDJSON and yield progress events.

    ``read_timeout`` bounds the wait for the next line (a stalled stream); without it
    ``timeout`` (default ``OLLAMA_PULL_TIMEOUT_SEC``) bounds every phase.

    Raises RuntimeError on Ollama error lines or HTTP failure.
    """
    if timeout is None:
        timeout = _pull_timeout_sec()
    http_timeout: float | httpx.Timeout = timeout
    if read_timeout is not None:
        http_timeout = httpx.Timeout(timeout, read=read_timeout)
    with httpx.stream(
        "POST",
        f"{_OLLAMA_URL}/api/pull",
        json={"name": name, "stream": True},
        timeout=http_timeout,
    ) as response:
        response.raise_for_status()
        for raw_line in response.iter_lines():
            if not raw_line:
                continue
            try:
                data = json.loads(raw_line)
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Invalid Ollama pull JSON: {exc}") from exc
            if not isinstance(data, dict):
                continue
            if data.get("error"):
                raise RuntimeError(str(data["error"]))
            total = data.get("total")
            completed = data.get("completed")
            progress_pct: int | None = None
            if isinstance(total, int) and total > 0 and isinstance(completed, int):
                progress_pct = min(100, max(0, round(100 * completed / total)))
            status = str(data.get("status") or "pulling")
            digest = data.get("digest")
            yield PullProgressEvent(
                status=status,
                digest=digest if isinstance(digest, str) and digest else None,
                completed=completed if isinstance(completed, int) else None,
                total=total if isinstance(total, int) else None,
                progress_pct=progress_pct,
            )


def pull_model(name: str, timeout: float | None = None) -> None:
    """Trigger an Ollama model pull (blocking until complete).

    Default timeout is long — multi-GB models (e.g. Gemma 4) often need 30+ minutes.
    Override with OLLAMA_PULL_TIMEOUT_SEC (seconds) or pass ``timeout`` explicitly.

    Raises httpx.HTTPStatusError on failure.
    """
    if timeout is None:
        timeout = _pull_timeout_sec()
    r = httpx.post(
        f"{_OLLAMA_URL}/api/pull",
        json={"name": name, "stream": False},
        timeout=timeout,
    )
    # A pull replaces what the model can do (a new tag, a newer build): forget the entry.
    clear_capabilities_cache(name)
    if r.is_success:
        return
    try:
        data = r.json()
        msg = data.get("error") if isinstance(data, dict) else None
    except Exception:
        msg = None
    if not msg:
        msg = (r.text or "").strip() or f"HTTP {r.status_code}"
    raise RuntimeError(msg)


def delete_model(name: str, timeout: float = 30.0) -> None:
    """Remove a locally pulled Ollama model.

    Raises httpx.HTTPStatusError on failure.
    """
    r = httpx.request(
        "DELETE",
        f"{_OLLAMA_URL}/api/delete",
        json={"name": name},
        timeout=timeout,
    )
    clear_capabilities_cache(name)
    r.raise_for_status()


# ---------------------------------------------------------------------------
# Public catalog helpers
# ---------------------------------------------------------------------------


def _load_fallback_catalog() -> list[dict]:
    """Load the bundled fallback catalog from disk."""
    try:
        with open(_FALLBACK_CATALOG_PATH) as f:
            return json.load(f)
    except Exception as exc:
        _log.error("Could not load fallback catalog: %s", exc)
        return []


_DISPLAY_NAME_OVERRIDES: dict[str, str] = {
    "deepseek-r1": "DeepSeek R1",
    "deepseek-v3.1": "DeepSeek V3.1",
    "deepseek-v3.2": "DeepSeek V3.2",
    "deepseek-r1.5": "DeepSeek R1.5",
    "gemma4": "Gemma 4",
}


def _prettify_name(raw: str) -> str:
    """Turn a slug like 'qwen2.5' or 'phi4-mini' into 'Qwen 2.5' or 'Phi4 Mini'.

    Checks _DISPLAY_NAME_OVERRIDES first for slugs the regex handles poorly
    (e.g. proper nouns that need exact capitalisation).
    """
    if raw in _DISPLAY_NAME_OVERRIDES:
        return _DISPLAY_NAME_OVERRIDES[raw]
    parts = re.split(r"[-_]", raw)
    result = []
    for p in parts:
        m = re.match(r"^([a-zA-Z]+)([\d].*)$", p)
        if m:
            result.append(m.group(1).capitalize() + " " + m.group(2))
        else:
            result.append(p.capitalize())
    return " ".join(result)


def get_curated_catalog() -> list[dict]:
    """Return the bundled curated catalog (public API wrapping the private loader)."""
    return _load_fallback_catalog()


def _base_name(name: str) -> str:
    """Return the base model name without tag (e.g. 'llama3.2:7b' → 'llama3.2')."""
    return name.split(":")[0].lower()


def _extract_tag(name: str) -> str | None:
    """Return the tag portion of a 'model:tag' string, or None."""
    parts = name.split(":", 1)
    return parts[1] if len(parts) == 2 else None


def fetch_catalog(timeout: float = 8.0) -> list[dict]:
    """Fetch the Ollama public catalog and return a normalised list.

    Falls back to the bundled JSON on any network/parse error.
    Each entry: {name, description, tags, pulls, updated_at}.
    """
    fallback = _load_fallback_catalog()
    # Build lookup: base_name → fallback entry (for enrichment)
    fallback_by_name = {_base_name(f["name"]): f for f in fallback}

    try:
        r = httpx.get(_CATALOG_URL, timeout=timeout, follow_redirects=True)
        r.raise_for_status()
        raw = r.json()
        # The Ollama registry API returns {"models": [...]}
        raw_models = raw if isinstance(raw, list) else raw.get("models", [])

        # Group live entries by base name so we can collect available tags.
        from collections import defaultdict

        by_base: dict[str, list[dict]] = defaultdict(list)
        for m in raw_models:
            full_name = m.get("name") or m.get("model", "")
            base = _base_name(full_name)
            tag = _extract_tag(full_name) or "latest"
            by_base[base].append({"full": full_name, "tag": tag, "raw": m})

        result = []
        for base, entries in by_base.items():
            tags = sorted({e["tag"] for e in entries if e["tag"] != "latest"}) or ["latest"]
            fb = fallback_by_name.get(base, {})
            first = entries[0]["raw"]
            entry: dict = {
                "name": base,
                "description": fb.get("description") or first.get("description", ""),
                "tags": fb.get("tags") or tags,
                "pulls": first.get("pull_count") or first.get("pulls", 0),
                "updated_at": first.get("updated_at", ""),
            }
            if fb.get("capabilities") is not None:
                entry["capabilities"] = fb["capabilities"]
            if fb.get("training_cutoff") is not None:
                entry["training_cutoff"] = fb["training_cutoff"]
            result.append(entry)

        # Prepend fallback entries that aren't in the live catalog, preserving order.
        live_bases = {r["name"] for r in result}
        prepend = [f for f in fallback if _base_name(f["name"]) not in live_bases]
        return prepend + result

    except Exception as exc:
        _log.warning("Catalog fetch failed (%s); using fallback", exc)
        return fallback
