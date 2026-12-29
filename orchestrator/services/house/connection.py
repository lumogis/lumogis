# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The household's Home Assistant and Frigate connections, read at the household tier.

Both are written only by the admin page (``routes/admin_house.py``) and read here with
``credential_tiers.household_get_payload``: never ``resolve_runtime_credential``, whose
user → household walk would let a member-tier row shadow the household's. Whether a
connection is on lives in ``app_settings`` so the chat tool list can be built without a
decrypt (ADR 218).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from urllib.parse import urlparse

import settings_store
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError

import config
from services import credential_tiers

_log = logging.getLogger(__name__)

HOMEASSISTANT = "homeassistant"
FRIGATE = "frigate"
KINDS = (HOMEASSISTANT, FRIGATE)
AVAILABLE_TTL_SEC = 30.0
URL_CHECK_BUDGET_SEC = 5.0
SPEECH_KEY = "house.homeassistant.speech"


@dataclass(frozen=True)
class HomeAssistantConnection:
    base_url: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class FrigateConnection:
    base_url: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    tls_cert_pem: str | None = field(default=None, repr=False)
    tls_fingerprint_sha256: str | None = None
    excluded_cameras: tuple[str, ...] = ()


def _key(kind: str) -> str:
    return f"house.{kind}.enabled"


def enabled(kind: str) -> bool:
    """On unless the stored value is exactly ``"false"`` (absent, empty, anything else = on)."""
    return settings_store.get_setting(_key(kind), config.get_metadata_store()) != "false"


def set_enabled(kind: str, on: bool) -> None:
    settings_store.put_settings(
        config.get_metadata_store(), {_key(kind): "true" if on else "false"}
    )
    clear_cache()


def forget_enabled(kind: str) -> None:
    """A removed connection forgets its switch, so a later re-add starts on (D11)."""
    settings_store.put_settings(config.get_metadata_store(), {_key(kind): ""})


def speech_enabled() -> bool:
    """Off unless the stored value is exactly ``"true"``: recordings go nowhere unasked."""
    return settings_store.get_setting(SPEECH_KEY, config.get_metadata_store()) == "true"


def set_speech_enabled(on: bool) -> None:
    settings_store.put_settings(
        config.get_metadata_store(), {SPEECH_KEY: "true" if on else "false"}
    )
    clear_cache()


# --- caches ----------------------------------------------------------------------------

_clearers: list[Callable[[], None]] = []
_lock = threading.Lock()
_available: tuple[float, bool] | None = None
_set_up: tuple[float, bool] | None = None
_frigate_attention = False


def register_cache_clearer(fn: Callable[[], None]) -> None:
    """Other house modules register how to empty their own caches (index, JWT, refusals)."""
    if fn not in _clearers:
        _clearers.append(fn)


def clear_cache() -> None:
    """Every admin write calls this; so does each test (conftest)."""
    global _available, _set_up, _frigate_attention
    with _lock:
        _available = None
        _set_up = None
        _frigate_attention = False
    for fn in list(_clearers):
        fn()


def frigate_needs_attention() -> bool:
    return _frigate_attention


def set_frigate_needs_attention(value: bool) -> None:
    global _frigate_attention
    _frigate_attention = value


# --- availability ----------------------------------------------------------------------


def house_available() -> bool:
    """Is Home Assistant connected and on? Metadata only (no decrypt); cached for 30 s.

    Clearing on every admin write is enough because Core runs one process (LUM-832); with
    several workers a member's next message could miss a just-saved connection for 30 s.
    """
    global _available
    now = time.monotonic()
    with _lock:
        if _available is not None and now - _available[0] < AVAILABLE_TTL_SEC:
            return _available[1]
    try:
        value = credential_tiers.household_get_record(HOMEASSISTANT) is not None and enabled(
            HOMEASSISTANT
        )
    except Exception:  # noqa: BLE001 — a failed check hides the tools, never breaks a chat
        _log.warning("house_available: could not read the Home Assistant record", exc_info=True)
        value = False
    with _lock:
        _available = (now, value)
    return value


def house_set_up() -> bool:
    """Did this household connect Home Assistant, on or off? Cached like ``house_available``.

    When that can't be read the answer is yes, and it isn't kept: whoever asks wants to know
    whether an old "the door is locked" could be about this home.
    """
    global _set_up
    now = time.monotonic()
    with _lock:
        if _set_up is not None and now - _set_up[0] < AVAILABLE_TTL_SEC:
            return _set_up[1]
    try:
        value = credential_tiers.household_get_record(HOMEASSISTANT) is not None
    except Exception:  # noqa: BLE001
        _log.warning("house_set_up: could not read the Home Assistant record", exc_info=True)
        return True
    with _lock:
        _set_up = (now, value)
    return value


# --- loading ---------------------------------------------------------------------------


def _checked_url(url: object) -> str:
    """The stored base URL, re-checked against the outbound policy at every load."""
    from services.outbound_http_url import bounded_resolver
    from services.outbound_http_url import validate_outbound_connector_base_url

    if not isinstance(url, str) or not url:
        raise HouseReadError("invalid_url")
    try:
        validate_outbound_connector_base_url(
            url, resolve_host=bounded_resolver(time.monotonic() + URL_CHECK_BUDGET_SEC)
        )
    except Exception:  # noqa: BLE001 — policy refusal, deadline or malformed: all "not usable"
        _log.warning("house: stored address no longer passes the outbound policy")
        raise HouseReadError("invalid_url") from None
    return url.rstrip("/")


def _payload(kind: str) -> dict | None:
    try:
        return credential_tiers.household_get_payload(kind)
    except credential_tiers.CredentialUnavailable:
        raise HouseReadError("credential_unavailable") from None


def load_home_assistant() -> HomeAssistantConnection:
    """The household's Home Assistant. Raises :class:`HouseNotConnected` when absent or off."""
    payload = _payload(HOMEASSISTANT)
    if payload is None:
        raise HouseNotConnected("not_configured")
    if not enabled(HOMEASSISTANT):
        raise HouseNotConnected("off")
    token = payload.get("token")
    if not isinstance(token, str) or not token:
        raise HouseReadError("credential_unavailable")
    return HomeAssistantConnection(_checked_url(payload.get("base_url")), token)


def load_frigate() -> FrigateConnection | None:
    """The household's Frigate; ``None`` when not configured or off."""
    payload = _payload(FRIGATE)
    if payload is None or not enabled(FRIGATE):
        return None
    return frigate_from_payload(payload)


def frigate_from_payload(payload: dict) -> FrigateConnection:
    cams = payload.get("excluded_cameras")
    return FrigateConnection(
        base_url=_checked_url(payload.get("base_url")),
        username=payload.get("username") or None,
        password=payload.get("password") or None,
        tls_cert_pem=payload.get("tls_cert_pem") or None,
        tls_fingerprint_sha256=payload.get("tls_fingerprint_sha256") or None,
        excluded_cameras=tuple(c for c in cams if isinstance(c, str))
        if isinstance(cams, list)
        else (),
    )


def load_excluded_cameras() -> tuple[str, ...]:
    """Cameras Lumogis may not read, whether or not Frigate itself is switched on.

    Fails closed: when the stored row cannot be read, the caller gets the error rather
    than an empty list that would read as "nothing is excluded".
    """
    payload = _payload(FRIGATE)
    cams = (payload or {}).get("excluded_cameras")
    return tuple(c for c in cams if isinstance(c, str)) if isinstance(cams, list) else ()


def house_hosts() -> set[str]:
    """Hosts of the stored connections, for the outbound ceiling (D20). Best effort."""
    hosts: set[str] = set()
    for kind in KINDS:
        try:
            payload = credential_tiers.household_get_payload(kind)
            host = urlparse((payload or {}).get("base_url") or "").hostname
            if host:
                hosts.add(host)
        except Exception:  # noqa: BLE001
            _log.warning("ceiling: could not read the stored %s address", kind, exc_info=True)
    return hosts
