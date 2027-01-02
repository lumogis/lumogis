# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Settings → Apps → Home Assistant: the only writer of the ``homeassistant`` and ``frigate`` rows.

A connection page, not a house page: it shows an address, whether a token or password is
saved, and a verdict from Test. It never shows a device, a state or an event. Every
generic credential router refuses both ids (``use_house_admin``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import ssl
import time
from datetime import datetime
from datetime import timezone

from auth import auth_enabled
from auth import get_user
from authz import require_admin
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from models.actions import AuditEntry
from models.admin_house import CAMERA_NAME
from models.admin_house import CertificateConfirm
from models.admin_house import EnabledPut
from models.admin_house import FrigatePublic
from models.admin_house import FrigatePut
from models.admin_house import HomeAssistantPublic
from models.admin_house import HomeAssistantPut
from models.admin_house import HomeAssistantSpeech
from models.admin_house import HousePublic
from models.admin_house import HouseTestResult
from models.speaker import SpeakerPublic
from models.speaker import SpeakerPut
from models.speaker import SpeakerSettingsOut
from models.speaker import SpeakerSettingsPut
from models.speaker import SpeakerTokenMinted
from models.speaker import SpeakerTokenPublic
from services.house import connection
from services.house import frigate_client
from services.house import registry as registry_mod
from services.house import speech as speech_mod
from services.house.connection import FRIGATE
from services.house.connection import HOMEASSISTANT
from services.house.errors import HouseReadError
from services.house.frigate_client import FrigateClient
from services.house.ha_client import HAClient
from services.house.verdicts import verdict
from services.speaker import SPEAKER_USER_ID
from services.speaker import settings as speaker_settings
from services.speaker import tokens as speaker_tokens
from services.speaker import turn as speaker_turn

from services import credential_tiers

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/house",
    tags=["admin-house"],
    dependencies=[Depends(require_admin)],
)

_INVALID_URL = (
    "That address isn't allowed. A private address needs to be listed in "
    "LUMOGIS_OUTBOUND_PRIVATE_HOST_ALLOWLIST when private addresses are refused; "
    "link-local addresses are never allowed."
)


# NOTE: when a saved credential can't be decrypted (the server key changed), every route here,
# the page's own GET included, answers 503, so the page can only offer "Try again". The way out
# is to restore the key. Letting an admin overwrite an unreadable credential from the page
# belongs to all household connectors at once.
def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail={"code": "credential_unavailable"}
    )


def _check_url(url: str) -> str:
    """The address, checked against the outbound policy before anything is stored (SSRF gate)."""
    from services.outbound_http_url import bounded_resolver
    from services.outbound_http_url import validate_outbound_connector_base_url

    try:
        validate_outbound_connector_base_url(
            url, resolve_host=bounded_resolver(time.monotonic() + connection.URL_CHECK_BUDGET_SEC)
        )
    except Exception:  # noqa: BLE001 — the text is fixed; the exception names hosts
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "invalid_url", "message": _INVALID_URL},
        ) from None
    return url.rstrip("/")


def _payload(kind: str) -> dict | None:
    try:
        return credential_tiers.household_get_payload(kind)
    except credential_tiers.CredentialUnavailable:
        raise _unavailable() from None


def _speaker_model_state() -> tuple[bool, str | None]:
    """Can a speaker turn run at all: a model on this computer that can call tools (D-M1)."""
    try:
        model = speaker_turn.speaker_model()
        if model is None:
            return False, "no_local_model"
        if not speaker_turn.model_supports_tools(model):
            return False, "no_tool_support"
        return True, None
    except Exception:  # noqa: BLE001 - the page still loads
        return False, "no_local_model"


def _rooms_level(configured: bool) -> str | None:
    """How much of Home Assistant's rooms Core can read: full, entities_only or none."""
    if not configured or not connection.house_available():
        return None
    try:
        conn = connection.load_home_assistant()
        return registry_mod.level_of(registry_mod.load(conn, deadline=time.monotonic() + 3))
    except Exception:  # noqa: BLE001
        return None


def _speech(configured: bool, rooms_level: str | None) -> HomeAssistantSpeech:
    if not configured:
        return HomeAssistantSpeech()
    # Rooms unreadable: the assistants are not asked, so a dead house is waited for once.
    found = speech_mod.status(lookup=rooms_level != "none")
    return HomeAssistantSpeech(
        enabled=connection.speech_enabled(),
        state=found.state,
        assistant=found.assistant,
        language=found.language,
    )


def _public() -> HousePublic:
    # Note: `_rooms_level` reads Home Assistant's registry (up to 3 s) on every call, so each admin
    # PUT that returns this model waits for it. Cache the level if a page ever feels slow.
    ha = _payload(HOMEASSISTANT)
    ha_rec = credential_tiers.household_get_record(HOMEASSISTANT) if ha else None
    fr = _payload(FRIGATE)
    fr_rec = credential_tiers.household_get_record(FRIGATE) if fr else None
    tools_ok, tools_reason = _speaker_model_state()
    rooms_level = _rooms_level(ha is not None)
    return HousePublic(
        speakers_model_tools=tools_ok,
        speakers_model_reason=tools_reason,
        speakers_need_sign_in=not auth_enabled(),
        rooms_level=rooms_level,
        speech=_speech(ha is not None, rooms_level),
        home_assistant=HomeAssistantPublic(
            configured=ha is not None,
            enabled=connection.enabled(HOMEASSISTANT) if ha is not None else False,
            base_url=(ha or {}).get("base_url"),
            updated_at=ha_rec.updated_at if ha_rec else None,
            updated_by=ha_rec.updated_by if ha_rec else None,
        ),
        frigate=FrigatePublic(
            configured=fr is not None,
            enabled=connection.enabled(FRIGATE) if fr is not None else False,
            base_url=(fr or {}).get("base_url"),
            signs_in=bool((fr or {}).get("username")),
            certificate_pinned=bool((fr or {}).get("tls_cert_pem")),
            fingerprint_sha256=(fr or {}).get("tls_fingerprint_sha256"),
            excluded_cameras=list((fr or {}).get("excluded_cameras") or []),
            needs_attention=connection.frigate_needs_attention(),
            updated_at=fr_rec.updated_at if fr_rec else None,
        ),
    )


def _audit(action: str, kind: str, user_id: str) -> None:
    try:
        from actions.audit import write_audit

        write_audit(
            AuditEntry(
                action_name=action,
                connector="admin",
                mode="system",
                input_summary=json.dumps({"kind": kind}),
                result_summary=json.dumps({}),
                executed_at=datetime.now(timezone.utc),
                user_id=user_id,
            )
        )
    except Exception:  # noqa: BLE001 — an audit failure must not undo the switch
        _log.exception("house: audit write failed for %s", action)


@router.get("", response_model=HousePublic)
def get_house() -> HousePublic:
    return _public()


@router.put(
    "/home-assistant", response_model=HousePublic, dependencies=[Depends(require_same_origin)]
)
def put_home_assistant(body: HomeAssistantPut, request: Request) -> HousePublic:
    base_url = _check_url(body.base_url)
    existing = _payload(HOMEASSISTANT) or {}
    token = body.token or existing.get("token")
    if not token:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "token_required", "message": "a first save needs the access token"},
        )
    if not existing and connection.speech_enabled():
        # The yes to recordings was for the connection before this one. Taken back before the
        # new one is saved, so a failure in between can't leave it on.
        connection.set_speech_enabled(False)
    caller = get_user(request)
    credential_tiers.household_put_payload(
        HOMEASSISTANT, {"base_url": base_url, "token": token}, actor=f"admin:{caller.user_id}"
    )
    connection.clear_cache()
    return _public()


@router.put(
    "/home-assistant/enabled",
    response_model=HousePublic,
    dependencies=[Depends(require_same_origin)],
)
def put_home_assistant_enabled(body: EnabledPut, request: Request) -> HousePublic:
    return _set_enabled(HOMEASSISTANT, body.enabled, request)


@router.put(
    "/home-assistant/speech",
    response_model=HousePublic,
    dependencies=[Depends(require_same_origin)],
)
def put_home_assistant_speech(body: EnabledPut, request: Request) -> HousePublic:
    if credential_tiers.household_get_record(HOMEASSISTANT) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"code": "not_configured"}
        )
    connection.set_speech_enabled(body.enabled)
    _audit(
        "house_speech_enabled" if body.enabled else "house_speech_disabled",
        HOMEASSISTANT,
        get_user(request).user_id,
    )
    return _public()


@router.delete(
    "/home-assistant", response_model=HousePublic, dependencies=[Depends(require_same_origin)]
)
def delete_home_assistant(request: Request) -> HousePublic:
    return _delete(HOMEASSISTANT, request)


@router.put("/frigate", response_model=HousePublic, dependencies=[Depends(require_same_origin)])
def put_frigate(body: FrigatePut, request: Request) -> HousePublic:
    base_url = _check_url(body.base_url)
    cameras: list[str] = []
    for name in body.excluded_cameras:
        if not CAMERA_NAME.match(name):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "bad_camera_name",
                    "message": "camera names use letters, digits, _ and -",
                },
            )
        if name.lower() not in {c.lower() for c in cameras}:
            cameras.append(name)
    existing = _payload(FRIGATE) or {}
    payload: dict = {"base_url": base_url, "excluded_cameras": cameras}
    # Omitted keeps the stored sign-in (the page never receives it back); "" clears it.
    username = existing.get("username", "") if body.username is None else body.username.strip()
    if username:
        payload["username"] = username
        password = body.password if body.password is not None else existing.get("password")
        if password:
            payload["password"] = password
    # A new address is a new machine: the confirmed certificate no longer applies.
    if existing.get("base_url") == base_url and existing.get("tls_cert_pem"):
        payload["tls_cert_pem"] = existing["tls_cert_pem"]
        payload["tls_fingerprint_sha256"] = existing.get("tls_fingerprint_sha256")
    caller = get_user(request)
    credential_tiers.household_put_payload(FRIGATE, payload, actor=f"admin:{caller.user_id}")
    connection.clear_cache()
    return _public()


@router.put(
    "/frigate/enabled", response_model=HousePublic, dependencies=[Depends(require_same_origin)]
)
def put_frigate_enabled(body: EnabledPut, request: Request) -> HousePublic:
    return _set_enabled(FRIGATE, body.enabled, request)


@router.delete("/frigate", response_model=HousePublic, dependencies=[Depends(require_same_origin)])
def delete_frigate(request: Request) -> HousePublic:
    return _delete(FRIGATE, request)


def _set_enabled(kind: str, on: bool, request: Request) -> HousePublic:
    if credential_tiers.household_get_record(kind) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"code": "not_configured"}
        )
    connection.set_enabled(kind, on)
    _audit(
        "house_connection_enabled" if on else "house_connection_disabled",
        kind,
        get_user(request).user_id,
    )
    return _public()


# NOTE: removing Frigate also removes its excluded-cameras list, so Home Assistant entities
# named after those cameras are visible again; the page says so in its confirmation.
def _delete(kind: str, request: Request) -> HousePublic:
    caller = get_user(request)
    credential_tiers.household_delete_payload(kind, actor=f"admin:{caller.user_id}")
    connection.forget_enabled(kind)
    connection.clear_cache()
    return _public()


# --- Test ------------------------------------------------------------------------------


def _test_result(v) -> HouseTestResult:
    return HouseTestResult(**{k: val for k, val in vars(v).items()})


@router.post(
    "/home-assistant/test",
    response_model=HouseTestResult,
    dependencies=[Depends(require_same_origin)],
)
def test_home_assistant() -> HouseTestResult:
    """Always 200: the verdict carries a failure. Makes no request when off or not set up."""
    try:
        if credential_tiers.household_get_record(HOMEASSISTANT) is None:
            return _test_result(verdict("not_configured"))
        if not connection.enabled(HOMEASSISTANT):
            return _test_result(verdict("disabled"))
        try:
            conn = connection.load_home_assistant()
        except HouseReadError as exc:
            return _test_result(
                verdict("invalid_config" if exc.code == "invalid_url" else "unreachable")
            )
        client = HAClient(conn)
        deadline = time.monotonic() + 15
        info = client.config(deadline=deadline, fresh=True)
        return _test_result(
            verdict(
                "verified",
                admin_token=client.is_admin_token(),
                version=info.get("version") if isinstance(info.get("version"), str) else None,
                time_zone=info.get("time_zone") if isinstance(info.get("time_zone"), str) else None,
            )
        )
    except HouseReadError as exc:
        return _test_result(verdict("auth_failed" if exc.code == "auth" else "unreachable"))
    except Exception:  # noqa: BLE001 — Test never answers 5xx
        _log.warning("house: Home Assistant test failed", exc_info=False)
        return _test_result(verdict("unreachable"))


def _presented_fingerprint(base_url: str) -> str | HouseTestResult:
    """The fingerprint the server shows now, or the verdict saying why it can't be read.

    Only the handshake: nothing is sent to that server, stored or trusted.
    """
    try:
        _pem, fingerprint = frigate_client.fetch_certificate(base_url)
    except HouseReadError as exc:
        return _test_result(
            verdict("invalid_config" if exc.code == "invalid_url" else "unreachable")
        )
    return fingerprint


def _pinned_tls_failure(conn: connection.FrigateConnection) -> HouseTestResult:
    """A pinned read failed the handshake: offer the certificate only if it is a new one."""
    presented = _presented_fingerprint(conn.base_url)
    if isinstance(presented, HouseTestResult):
        return presented
    pinned = conn.tls_fingerprint_sha256
    if not pinned:
        der = ssl.PEM_cert_to_DER_cert(conn.tls_cert_pem)
        pinned = hashlib.sha256(der).hexdigest()
    if presented == pinned:  # expired, say: confirming the same certificate again won't help
        return _test_result(verdict("tls_failed"))
    return _test_result(verdict("certificate_changed", fingerprint_sha256=presented))


@router.post(
    "/frigate/test", response_model=HouseTestResult, dependencies=[Depends(require_same_origin)]
)
def test_frigate() -> HouseTestResult:
    conn = None
    try:
        payload = _payload(FRIGATE)
        if payload is None:
            return _test_result(verdict("not_configured"))
        if not connection.enabled(FRIGATE):
            return _test_result(verdict("disabled"))
        try:
            conn = connection.frigate_from_payload(payload)
        except HouseReadError:
            return _test_result(verdict("invalid_config"))
        if conn.base_url.startswith("https://") and not conn.tls_cert_pem:
            presented = _presented_fingerprint(conn.base_url)
            if isinstance(presented, HouseTestResult):
                return presented
            return _test_result(verdict("certificate_unconfirmed", fingerprint_sha256=presented))
        client = FrigateClient(conn)
        deadline = time.monotonic() + 20
        version = client.version(deadline=deadline)
        names, source = client.known_cameras(deadline=deadline)
        return _test_result(
            verdict("verified", version=version, known_cameras=names, known_cameras_source=source)
        )
    except HouseReadError as exc:
        if exc.code == "tls":
            if conn is None or not conn.tls_cert_pem:
                return _test_result(verdict("tls_failed"))
            try:
                return _pinned_tls_failure(conn)
            except Exception:  # noqa: BLE001 - Test never answers 5xx
                _log.warning("house: Frigate certificate comparison failed", exc_info=False)
                return _test_result(verdict("tls_failed"))
        if exc.code in ("auth", "sign_in_refused"):
            return _test_result(verdict("auth_failed"))
        return _test_result(verdict("unreachable"))
    except Exception:  # noqa: BLE001
        _log.warning("house: Frigate test failed", exc_info=False)
        return _test_result(verdict("unreachable"))


@router.post(
    "/frigate/certificate", response_model=HousePublic, dependencies=[Depends(require_same_origin)]
)
def confirm_frigate_certificate(body: CertificateConfirm, request: Request) -> HousePublic:
    """Pin the certificate whose fingerprint the admin read off Test (fetched again, compared)."""
    payload = _payload(FRIGATE)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"code": "not_configured"}
        )
    base_url = payload.get("base_url") or ""
    if not base_url.startswith("https://"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "not_https", "message": "only an https address has a certificate"},
        )
    try:
        pem, fingerprint = frigate_client.fetch_certificate(base_url)
    except HouseReadError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail={"code": "unreachable"}
        ) from None
    if fingerprint != body.fingerprint_sha256:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "certificate_changed",
                "message": "The server now shows a different certificate. Test again and compare.",
            },
        )
    payload["tls_cert_pem"] = pem
    payload["tls_fingerprint_sha256"] = fingerprint
    caller = get_user(request)
    credential_tiers.household_put_payload(FRIGATE, payload, actor=f"admin:{caller.user_id}")
    connection.clear_cache()
    return _public()


# -- Home Assistant speakers (LUM-907) --------------------------------------------------------

ALWAYS_OFF_LIMITS = [
    "every lock",
    "every alarm panel",
    "garage and gate covers",
    "anything named garage or gate",
    "doors, locks and alarm sirens wired as a switch or a cover",
]


def _speaker_audit(action: str, user_id: str, summary: dict) -> None:
    try:
        from actions.audit import write_audit

        write_audit(
            AuditEntry(
                action_name=action,
                connector="speaker",
                mode="system",
                input_summary=json.dumps(summary, default=str),
                result_summary=json.dumps({}),
                executed_at=datetime.now(timezone.utc),
                user_id=user_id,
            )
        )
    except Exception:  # noqa: BLE001 - an audit failure must not undo the change
        _log.exception("speaker: audit write failed for %s", action)


def _token_public(t: speaker_tokens.SpeakerToken) -> SpeakerTokenPublic:
    return SpeakerTokenPublic(
        id=t.id, label=t.label, created_at=t.created_at, last_used_at=t.last_used_at
    )


@router.get("/speaker-tokens", response_model=list[SpeakerTokenPublic])
def list_speaker_tokens() -> list[SpeakerTokenPublic]:
    return [_token_public(t) for t in speaker_tokens.list_tokens()]


@router.post(
    "/speaker-tokens",
    status_code=status.HTTP_201_CREATED,
    response_model=SpeakerTokenMinted,
    dependencies=[Depends(require_same_origin)],
)
def mint_speaker_token(body: dict, request: Request):
    from fastapi.responses import JSONResponse

    if not auth_enabled():  # anyone on the network would be admin and could mint one
        return JSONResponse(status_code=409, content={"error": "sign_in_required"})
    label = body.get("label") if isinstance(body, dict) else None
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 60:
        raise HTTPException(status_code=422, detail="label must be 1 to 60 characters")
    try:
        token, plaintext = speaker_tokens.mint(label, actor_user_id=get_user(request).user_id)
    except speaker_tokens.TooManyTokens:
        return JSONResponse(status_code=409, content={"error": "too_many_tokens"})
    return SpeakerTokenMinted(**_token_public(token).model_dump(), token=plaintext)


@router.delete(
    "/speaker-tokens/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_same_origin)],
)
def revoke_speaker_token(token_id: str, request: Request) -> None:
    if not speaker_tokens.revoke(token_id, actor_user_id=get_user(request).user_id):
        raise HTTPException(status_code=404, detail="not_found")


def _settings_out() -> SpeakerSettingsOut:
    import permissions

    mode = permissions.get_connector_mode(user_id=SPEAKER_USER_ID, connector="homeassistant")
    return SpeakerSettingsOut(
        operate_mode=mode if mode in ("DO", "ASK") else "ASK",
        off_limits_entities=speaker_settings.off_limits_entities(),
        always_off_limits=ALWAYS_OFF_LIMITS,
    )


@router.get("/speaker-settings", response_model=SpeakerSettingsOut)
def get_speaker_settings() -> SpeakerSettingsOut:
    return _settings_out()


@router.put(
    "/speaker-settings",
    response_model=SpeakerSettingsOut,
    dependencies=[Depends(require_same_origin)],
)
def put_speaker_settings(body: SpeakerSettingsPut, request: Request) -> SpeakerSettingsOut:
    import permissions

    from services import permission_connectors

    # Same refusal as the other permission routes, before anything is saved (LUM-914).
    if body.operate_mode == "DO" and permission_connectors.do_mode_refused("homeassistant"):
        raise HTTPException(status_code=403, detail={"error": "hard_limited_connector"})
    try:
        speaker_settings.set_off_limits_entities(body.off_limits_entities)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    permissions.set_connector_mode(
        user_id=SPEAKER_USER_ID, connector="homeassistant", mode=body.operate_mode
    )
    _speaker_audit(
        "__speaker__.settings",
        get_user(request).user_id,
        {"operate_mode": body.operate_mode, "off_limits_count": len(body.off_limits_entities)},
    )
    return _settings_out()


def _speaker_public(s: speaker_settings.Speaker) -> SpeakerPublic:
    return SpeakerPublic(
        satellite_id=s.satellite_id,
        area_id=s.area_id,
        label=s.label,
        last_seen=s.last_seen,
    )


@router.get("/speakers", response_model=list[SpeakerPublic])
def list_speakers() -> list[SpeakerPublic]:
    return [_speaker_public(s) for s in speaker_settings.list_speakers()]


@router.put(
    "/speakers/{satellite_id}",
    response_model=SpeakerPublic,
    dependencies=[Depends(require_same_origin)],
)
def put_speaker(satellite_id: str, body: SpeakerPut, request: Request) -> SpeakerPublic:
    updated = speaker_settings.set_speaker(satellite_id, label=body.label)
    if updated is None:
        raise HTTPException(status_code=404, detail="not_found")
    _speaker_audit(
        "__speaker__.speaker",
        get_user(request).user_id,
        {"satellite_id": satellite_id},
    )
    return _speaker_public(updated)
