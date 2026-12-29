# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/house``: the only writer of the Home Assistant and Frigate connections."""

from __future__ import annotations

import hashlib
import json
import ssl

import httpx
import pytest
from fastapi.testclient import TestClient
from routes import admin_house
from services.house import connection
from services.house import frigate_client
from services.house.errors import HouseReadError
from services.house.frigate_client import FrigateClient
from services.house.ha_client import HAClient
from tests.test_credential_tiers_routes import _mint_jwt
from tests.test_credential_tiers_routes import _RoutesFakeStore
from tests.test_credential_tiers_routes import _seed
from tests.test_credential_tiers_routes import auth_env  # noqa: F401 - fixture
from tests.test_house_frigate_client import TlsServer
from tests.test_house_frigate_client import make_cert

from tests import _house_fakes as fakes

BASE = "/api/v1/admin/house"
PIN = ("-----BEGIN CERTIFICATE-----\nPINNED\n-----END CERTIFICATE-----\n", "ab" * 32)
CHANGED = ("-----BEGIN CERTIFICATE-----\nOTHER\n-----END CERTIFICATE-----\n", "cd" * 32)


class HouseStore(_RoutesFakeStore):
    """The tier store plus ``app_settings`` (the on/off switch)."""

    def __init__(self) -> None:
        super().__init__()
        self.app_settings: dict[str, str] = {}

    def fetch_one(self, query, params=None):
        if "from app_settings" in query.lower():
            value = self.app_settings.get(params[0])
            return None if value is None else {"value": value}
        return super().fetch_one(query, params)

    def execute(self, query, params=None):
        if "into app_settings" in query.lower():
            self.app_settings[params[0]] = params[1]
            return None
        return super().execute(query, params)


@pytest.fixture
def store(monkeypatch):
    import config as _config
    from services import _credential_internals as ci

    s = HouseStore()
    _config._instances["metadata_store"] = s
    ci.reset_for_tests()
    yield s
    _config._instances.pop("metadata_store", None)
    ci.reset_for_tests()


@pytest.fixture
def client(store, auth_env):  # noqa: F811
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def admin(store, auth_env):  # noqa: F811
    uid = _seed(store, email="admin@home.lan", role="admin")
    return {"Authorization": f"Bearer {_mint_jwt(uid, 'admin')}"}


@pytest.fixture
def member(store, auth_env):  # noqa: F811
    uid = _seed(store, email="alice@home.lan", role="user")
    return {"Authorization": f"Bearer {_mint_jwt(uid, 'user')}"}


def put_ha(client, admin, **body):
    body.setdefault("base_url", fakes.HA_URL)
    body.setdefault("token", fakes.TOKEN)
    return client.put(f"{BASE}/home-assistant", json=body, headers=admin)


def put_fr(client, admin, **body):
    body.setdefault("base_url", fakes.FR_URL)
    return client.put(f"{BASE}/frigate", json=body, headers=admin)


# --- access ----------------------------------------------------------------------------

ROUTES = [
    ("GET", ""),
    ("PUT", "/home-assistant"),
    ("PUT", "/home-assistant/enabled"),
    ("PUT", "/home-assistant/speech"),
    ("DELETE", "/home-assistant"),
    ("POST", "/home-assistant/test"),
    ("PUT", "/frigate"),
    ("PUT", "/frigate/enabled"),
    ("DELETE", "/frigate"),
    ("POST", "/frigate/test"),
    ("POST", "/frigate/certificate"),
]


@pytest.mark.parametrize("method,path", ROUTES)
def test_member_gets_403_and_anonymous_401(client, member, method, path):
    assert client.request(method, BASE + path, json={}, headers=member).status_code == 403
    assert client.request(method, BASE + path, json={}).status_code in (401, 403)


# --- Talk's speech recognition (LUM-1216) ----------------------------------------------


def _speech(client, admin):
    return client.get(BASE, headers=admin).json()["speech"]


@pytest.fixture
def quiet_house(monkeypatch):
    """No sockets: the rooms and the assistants are what the test says."""
    from services.house import registry
    from services.house import speech

    said = {"platform": "wyoming", "rooms": True}
    pipelines = [{"id": "p", "name": "Helper", "stt_engine": "stt.w", "stt_language": "de"}]
    monkeypatch.setattr(registry, "load_assistants", lambda conn, *, deadline: (pipelines, "p"))
    monkeypatch.setattr(
        registry,
        "load",
        lambda conn, deadline=None: (
            registry.Registry("full", entity_platform={"stt.w": said["platform"]})
            if said["rooms"]
            else None
        ),
    )
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    speech._clear()
    yield said
    speech._clear()


def test_speech_is_off_at_first_and_says_what_it_would_use(client, admin, store, quiet_house):
    assert _speech(client, admin) == {
        "enabled": False,
        "state": None,
        "assistant": None,
        "language": None,
    }
    put_ha(client, admin)
    assert _speech(client, admin) == {
        "enabled": False,
        "state": "ready",
        "assistant": "Helper",
        "language": "de",
    }


def test_speech_switch_on_off_is_audited_and_delete_forgets_it(client, admin, store, quiet_house):
    put_ha(client, admin)
    for on in (True, False, True):
        r = client.put(f"{BASE}/home-assistant/speech", json={"enabled": on}, headers=admin)
        assert r.status_code == 200 and r.json()["speech"]["enabled"] is on
        row = [a for a in store.audit_log_rows if a["action_name"].startswith("house_speech")][-1]
        assert row["action_name"] == f"house_speech_{'enabled' if on else 'disabled'}"
        assert row["user_id"]
    # Switching Home Assistant off keeps it; removing the connection forgets it.
    client.put(f"{BASE}/home-assistant/enabled", json={"enabled": False}, headers=admin)
    assert _speech(client, admin) == {
        "enabled": True,
        "state": None,
        "assistant": None,
        "language": None,
    }
    client.delete(f"{BASE}/home-assistant", headers=admin)
    put_ha(client, admin)
    assert _speech(client, admin)["enabled"] is False


def test_a_new_connection_starts_with_speech_off_whatever_was_left_behind(
    client, admin, store, quiet_house
):
    put_ha(client, admin)
    client.put(f"{BASE}/home-assistant/speech", json={"enabled": True}, headers=admin)
    put_ha(client, admin, token="u" * 40)  # the same connection, a new token: the yes stays
    assert _speech(client, admin)["enabled"] is True
    client.delete(f"{BASE}/home-assistant", headers=admin)
    assert store.app_settings[connection.SPEECH_KEY] == "true"  # not cleared on the way out
    put_ha(client, admin)
    assert _speech(client, admin)["enabled"] is False


def test_the_old_yes_is_taken_back_before_a_new_connection_is_saved(
    client, admin, store, quiet_house, monkeypatch
):
    store.app_settings[connection.SPEECH_KEY] = "true"
    seen = []
    real = admin_house.credential_tiers.household_put_payload

    def put(*args, **kw):
        seen.append(store.app_settings[connection.SPEECH_KEY])
        return real(*args, **kw)

    monkeypatch.setattr(admin_house.credential_tiers, "household_put_payload", put)
    assert put_ha(client, admin).status_code == 200
    assert seen == ["false"]


def test_speech_switch_is_404_when_not_connected(client, admin, store):
    r = client.put(f"{BASE}/home-assistant/speech", json={"enabled": True}, headers=admin)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_configured"
    assert connection.SPEECH_KEY not in store.app_settings


def test_speech_switch_refuses_another_origin():
    """A bearer request skips the origin check by design, so the dependency is what to pin."""
    from csrf import require_same_origin
    from routes.admin_house import router

    (route,) = [r for r in router.routes if r.path.endswith("/home-assistant/speech")]
    assert require_same_origin in [d.call for d in route.dependant.dependencies]


@pytest.mark.parametrize("state", ["none", "online_only", "remote", "unreadable", "paused"])
def test_speech_states_reach_the_page(client, admin, quiet_house, monkeypatch, state):
    from services.house import registry
    from services.house import speech

    from services import task_models

    put_ha(client, admin)
    asked: list[object] = []
    if state == "none":
        monkeypatch.setattr(registry, "load_assistants", lambda conn, *, deadline: ([], None))
    elif state == "online_only":
        quiet_house["platform"] = "cloud"
    elif state == "remote":
        monkeypatch.setattr(task_models, "house_ips", lambda url: [])
    elif state == "unreadable":
        quiet_house["rooms"] = False  # then the assistants are not asked
        monkeypatch.setattr(registry, "load_assistants", lambda conn, *, deadline: asked.append(1))
    else:
        monkeypatch.setattr(speech, "_is_paused", lambda key: True)
    speech._clear()  # saving the connection already looked the engine up
    assert _speech(client, admin)["state"] == state
    assert asked == []


def test_speech_state_when_speech_to_text_is_off(client, admin, quiet_house, monkeypatch):
    put_ha(client, admin)
    monkeypatch.setenv("STT_BACKEND", "none")
    assert _speech(client, admin)["state"] == "stt_off"


# --- Home Assistant --------------------------------------------------------------------


def test_put_get_round_trip_never_returns_the_token(client, admin):
    r = put_ha(client, admin)
    assert r.status_code == 200, r.text
    got = client.get(BASE, headers=admin).json()
    ha = got["home_assistant"]
    assert ha["configured"] and ha["enabled"] and ha["base_url"] == fakes.HA_URL
    assert ha["updated_by"]
    assert fakes.TOKEN not in client.get(BASE, headers=admin).text and fakes.TOKEN not in r.text
    assert not got["frigate"]["configured"]


def test_first_save_requires_token_and_later_save_keeps_it(client, admin):
    r = client.put(f"{BASE}/home-assistant", json={"base_url": fakes.HA_URL}, headers=admin)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "token_required"
    assert put_ha(client, admin).status_code == 200
    assert (
        client.put(
            f"{BASE}/home-assistant", json={"base_url": "http://10.0.0.9:8123"}, headers=admin
        ).status_code
        == 200
    )
    from services import credential_tiers

    assert credential_tiers.household_get_payload("homeassistant") == {
        "base_url": "http://10.0.0.9:8123",
        "token": fakes.TOKEN,
    }


def test_link_local_address_is_refused_with_a_fixed_message(client, admin):
    r = put_ha(client, admin, base_url="http://169.254.169.254")
    assert r.status_code == 422
    d = r.json()["detail"]
    assert d["code"] == "invalid_url" and "169.254" not in d["message"]
    assert "LUMOGIS_OUTBOUND_PRIVATE_HOST_ALLOWLIST" in d["message"]


def test_enabled_toggle_404_when_not_configured_then_audited(client, admin, store):
    r = client.put(f"{BASE}/home-assistant/enabled", json={"enabled": False}, headers=admin)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_configured"
    put_ha(client, admin)
    r = client.put(f"{BASE}/home-assistant/enabled", json={"enabled": False}, headers=admin)
    assert r.status_code == 200 and r.json()["home_assistant"]["enabled"] is False
    assert not connection.house_available()
    row = [a for a in store.audit_log_rows if a["action_name"].startswith("house_connection")][-1]
    assert row["action_name"] == "house_connection_disabled"
    assert row["connector"] == "admin" and row["mode"] == "system" and row["user_id"]
    assert json.loads(row["input_summary"]) == {"kind": "homeassistant"}


def test_delete_clears_the_switch_so_readd_starts_on(client, admin, store):
    put_ha(client, admin)
    client.put(f"{BASE}/home-assistant/enabled", json={"enabled": False}, headers=admin)
    assert client.delete(f"{BASE}/home-assistant", headers=admin).status_code == 200
    assert client.delete(f"{BASE}/home-assistant", headers=admin).status_code == 200  # idempotent
    put_ha(client, admin)
    assert client.get(BASE, headers=admin).json()["home_assistant"]["enabled"] is True
    assert connection.house_available()


def test_an_admin_write_clears_the_availability_cache(client, admin):
    assert connection.house_available() is False
    put_ha(client, admin)
    assert connection.house_available() is True


def test_test_when_not_configured_and_when_off_makes_no_request(client, admin, monkeypatch):
    def nope(req):
        raise AssertionError("Test made a request")

    monkeypatch.setattr(HAClient, "default_transport", httpx.MockTransport(nope))
    r = client.post(f"{BASE}/home-assistant/test", headers=admin)
    assert r.status_code == 200 and r.json()["code"] == "not_configured"
    put_ha(client, admin)
    client.put(f"{BASE}/home-assistant/enabled", json={"enabled": False}, headers=admin)
    assert client.post(f"{BASE}/home-assistant/test", headers=admin).json()["code"] == "disabled"


def test_test_verified_with_time_zone_and_user_token_is_not_admin(client, admin, monkeypatch):
    put_ha(client, admin)
    fake = fakes.FakeHA()
    base = fake.__call__

    def with_probe(req):
        if "lumogis-admin-probe" in req.url.path:
            return httpx.Response(401)
        return base(req)

    monkeypatch.setattr(HAClient, "default_transport", httpx.MockTransport(with_probe))
    body = client.post(f"{BASE}/home-assistant/test", headers=admin).json()
    assert body["code"] == "verified" and body["ok"] is True
    assert body["time_zone"] == "Asia/Kolkata" and body["admin_token"] is False


def test_test_flags_an_administrators_token(client, admin, monkeypatch):
    put_ha(client, admin)
    base = fakes.FakeHA()

    def with_probe(req):
        if "lumogis-admin-probe" in req.url.path:
            return httpx.Response(400)
        return base(req)

    monkeypatch.setattr(HAClient, "default_transport", httpx.MockTransport(with_probe))
    assert client.post(f"{BASE}/home-assistant/test", headers=admin).json()["admin_token"] is True


@pytest.mark.parametrize(
    "transport,code",
    [
        (lambda req: httpx.Response(401), "auth_failed"),
        (
            lambda req: (_ for _ in ()).throw(httpx.ConnectError("no route to 10.0.0.5")),
            "unreachable",
        ),
    ],
)
def test_test_failures_are_verdicts_not_errors(client, admin, monkeypatch, transport, code):
    put_ha(client, admin)
    monkeypatch.setattr(HAClient, "default_transport", httpx.MockTransport(transport))
    r = client.post(f"{BASE}/home-assistant/test", headers=admin)
    assert r.status_code == 200 and r.json()["code"] == code and r.json()["ok"] is False
    assert "10.0.0.5" not in r.text


def test_test_endpoint_never_5xx_when_the_handler_blows_up(client, admin, monkeypatch):
    put_ha(client, admin)

    def boom(self, *a, **k):
        raise RuntimeError("secret-internal-detail 10.0.0.5")

    monkeypatch.setattr(HAClient, "config", boom)
    r = client.post(f"{BASE}/home-assistant/test", headers=admin)
    assert r.status_code == 200 and r.json()["code"] == "unreachable"
    assert "secret-internal" not in r.text


# --- Frigate ---------------------------------------------------------------------------


def test_frigate_put_keeps_password_clears_with_empty_username_and_dedupes_cameras(client, admin):
    from services import credential_tiers

    put_fr(
        client,
        admin,
        username="lumogis",
        password="pw-1",
        excluded_cameras=["Bedroom", "bedroom", "yard"],
    )
    p = credential_tiers.household_get_payload("frigate")
    assert p["password"] == "pw-1" and p["excluded_cameras"] == ["Bedroom", "yard"]
    put_fr(client, admin, username="lumogis")  # password omitted: kept
    assert credential_tiers.household_get_payload("frigate")["password"] == "pw-1"
    put_fr(client, admin, username="")
    p = credential_tiers.household_get_payload("frigate")
    assert "username" not in p and "password" not in p
    body = client.get(BASE, headers=admin).json()["frigate"]
    assert body["signs_in"] is False and "pw-1" not in client.get(BASE, headers=admin).text


def test_frigate_save_without_username_keeps_the_stored_sign_in(client, admin):
    from services import credential_tiers

    put_fr(client, admin, username="lumogis", password="pw-1")
    put_fr(client, admin, excluded_cameras=["yard"])  # the page leaves an untouched username out
    p = credential_tiers.household_get_payload("frigate")
    assert (
        p["username"] == "lumogis" and p["password"] == "pw-1" and p["excluded_cameras"] == ["yard"]
    )


def test_home_assistant_test_is_not_answered_from_a_cached_config(client, admin, monkeypatch):
    put_ha(client, admin)
    monkeypatch.setattr(HAClient, "default_transport", httpx.MockTransport(fakes.FakeHA()))
    HAClient(
        connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN)
    ).config()  # primes the cache
    monkeypatch.setattr(
        HAClient, "default_transport", httpx.MockTransport(lambda r: httpx.Response(401))
    )
    assert client.post(f"{BASE}/home-assistant/test", headers=admin).json()["code"] == "auth_failed"


@pytest.mark.parametrize("name", ["bed room", "", "x" * 65, "café", "a/b"])
def test_bad_camera_name_422(client, admin, name):
    r = put_fr(client, admin, excluded_cameras=[name])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "bad_camera_name"


def test_frigate_changed_url_clears_the_pin_and_same_url_keeps_it(client, admin, monkeypatch):
    from services import credential_tiers

    monkeypatch.setattr(frigate_client, "_fetch_unverified_certificate", lambda a, p, *_: PIN)
    put_fr(client, admin, base_url="https://10.0.0.6:8971")
    r = client.post(
        f"{BASE}/frigate/certificate", json={"fingerprint_sha256": PIN[1]}, headers=admin
    )
    assert r.status_code == 200 and r.json()["frigate"]["certificate_pinned"] is True
    put_fr(client, admin, base_url="https://10.0.0.6:8971", excluded_cameras=["yard"])
    assert credential_tiers.household_get_payload("frigate")["tls_cert_pem"] == PIN[0]
    put_fr(client, admin, base_url="https://10.0.0.7:8971")
    assert "tls_cert_pem" not in credential_tiers.household_get_payload("frigate")


def test_https_without_a_pin_answers_certificate_unconfirmed_with_the_fingerprint(
    client, admin, monkeypatch
):
    monkeypatch.setattr(frigate_client, "_fetch_unverified_certificate", lambda a, p, *_: PIN)
    put_fr(client, admin, base_url="https://10.0.0.6:8971")
    body = client.post(f"{BASE}/frigate/test", headers=admin).json()
    assert body["code"] == "certificate_unconfirmed" and body["fingerprint_sha256"] == PIN[1]


def test_certificate_confirm_mismatch_is_409_and_http_is_422(client, admin, monkeypatch):
    monkeypatch.setattr(frigate_client, "_fetch_unverified_certificate", lambda a, p, *_: CHANGED)
    put_fr(client, admin, base_url="https://10.0.0.6:8971")
    r = client.post(
        f"{BASE}/frigate/certificate", json={"fingerprint_sha256": PIN[1]}, headers=admin
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "certificate_changed"
    from services import credential_tiers

    assert "tls_cert_pem" not in credential_tiers.household_get_payload("frigate")
    put_fr(client, admin, base_url="http://10.0.0.6:5000")
    r = client.post(
        f"{BASE}/frigate/certificate", json={"fingerprint_sha256": PIN[1]}, headers=admin
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "not_https"
    assert (
        client.post(
            f"{BASE}/frigate/certificate", json={"fingerprint_sha256": "zz"}, headers=admin
        ).status_code
        == 422
    )


def test_certificate_confirm_404_when_no_frigate(client, admin):
    r = client.post(
        f"{BASE}/frigate/certificate", json={"fingerprint_sha256": PIN[1]}, headers=admin
    )
    assert r.status_code == 404


def test_frigate_test_verified_lists_cameras_and_http_needs_no_certificate(
    client, admin, monkeypatch
):
    put_fr(client, admin, username="lumogis", password="pw", excluded_cameras=["bedroom"])
    monkeypatch.setattr(
        FrigateClient,
        "default_transport",
        httpx.MockTransport(fakes.FakeFrigate(cameras=["driveway", "front_door"])),
    )
    body = client.post(f"{BASE}/frigate/test", headers=admin).json()
    assert body["code"] == "verified" and body["version"] == "0.16.0-test"
    assert (
        body["known_cameras"] == ["driveway", "front_door"]
        and body["known_cameras_source"] == "config"
    )


def _pinned_handshake_failure(client, admin, monkeypatch):
    """A pinned Frigate whose next read fails the TLS handshake."""
    monkeypatch.setattr(frigate_client, "_fetch_unverified_certificate", lambda a, p, *_: PIN)
    put_fr(client, admin, base_url="https://10.0.0.6:8971")
    client.post(f"{BASE}/frigate/certificate", json={"fingerprint_sha256": PIN[1]}, headers=admin)

    def handshake(req):
        raise httpx.ConnectError("handshake") from ssl.SSLCertVerificationError("bad certificate")

    monkeypatch.setattr(FrigateClient, "default_transport", httpx.MockTransport(handshake))


def test_frigate_test_pinned_handshake_failure_is_certificate_changed(client, admin, monkeypatch):
    _pinned_handshake_failure(client, admin, monkeypatch)
    monkeypatch.setattr(frigate_client, "_fetch_unverified_certificate", lambda a, p, *_: CHANGED)
    body = client.post(f"{BASE}/frigate/test", headers=admin).json()
    assert body["code"] == "certificate_changed" and body["fingerprint_sha256"] == CHANGED[1]
    assert client.get(BASE, headers=admin).json()["frigate"]["needs_attention"] is True


def test_frigate_test_same_certificate_failing_is_tls_failed(client, admin, monkeypatch):
    """An expired pinned certificate, say: confirming the same one again would not help."""
    _pinned_handshake_failure(client, admin, monkeypatch)
    body = client.post(f"{BASE}/frigate/test", headers=admin).json()
    assert body["code"] == "tls_failed" and body["fingerprint_sha256"] is None


def test_frigate_test_without_a_stored_fingerprint_compares_the_pinned_pem(
    client, admin, monkeypatch
):
    from services import credential_tiers

    pem, _key = make_cert(False)
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    _pinned_handshake_failure(client, admin, monkeypatch)
    payload = credential_tiers.household_get_payload("frigate")
    payload["tls_cert_pem"] = pem
    del payload["tls_fingerprint_sha256"]
    credential_tiers.household_put_payload("frigate", payload, actor="admin:test")
    monkeypatch.setattr(
        frigate_client, "_fetch_unverified_certificate", lambda a, p, *_: (pem, fingerprint)
    )
    assert client.post(f"{BASE}/frigate/test", headers=admin).json()["code"] == "tls_failed"


@pytest.mark.parametrize(
    "error,code", [("unreachable", "unreachable"), ("invalid_url", "invalid_config")]
)
def test_frigate_test_pinned_and_the_certificate_cannot_be_fetched(
    client, admin, monkeypatch, error, code
):
    _pinned_handshake_failure(client, admin, monkeypatch)

    def fail(base_url):
        raise HouseReadError(error)

    monkeypatch.setattr(frigate_client, "fetch_certificate", fail)
    body = client.post(f"{BASE}/frigate/test", headers=admin).json()
    assert body["code"] == code and body["fingerprint_sha256"] is None


def test_a_new_certificate_is_offered_and_trusted_only_once_confirmed(client, admin, tmp_path):
    """Real TLS: Frigate swaps certificate A for B between two Tests."""
    from services import credential_tiers

    pem_a, key_a = make_cert(False)
    pem_b, key_b = make_cert(False)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    server = TlsServer(tmp_path / "a", pem_a, key_a)
    other = TlsServer(tmp_path / "b", pem_b, key_b)
    other.close()  # only its context is used: the same address now presents B

    def run_test():
        return client.post(f"{BASE}/frigate/test", headers=admin).json()

    def confirm(fingerprint):
        return client.post(
            f"{BASE}/frigate/certificate",
            json={"fingerprint_sha256": fingerprint},
            headers=admin,
        )

    try:
        put_fr(
            client,
            admin,
            base_url=f"https://127.0.0.1:{server.port}",
            username="lumogis",
            password="pw-secret",
        )
        fp_a = run_test()["fingerprint_sha256"]
        assert confirm(fp_a).status_code == 200
        assert run_test()["code"] == "verified"
        pinned = credential_tiers.household_get_payload("frigate")

        server.ctx = other.ctx
        server.received.clear()
        connection.clear_cache()  # so the next read has to sign in again
        body = run_test()
        fp_b = body["fingerprint_sha256"]
        assert body["code"] == "certificate_changed" and fp_b and fp_b != fp_a
        assert server.received == []  # no sign-in, no request
        assert credential_tiers.household_get_payload("frigate") == pinned
        assert client.get(BASE, headers=admin).json()["frigate"]["needs_attention"] is True

        r = confirm(fp_a)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "certificate_changed"
        assert credential_tiers.household_get_payload("frigate") == pinned

        r = confirm(fp_b)
        assert r.status_code == 200
        assert r.json()["frigate"]["fingerprint_sha256"] == fp_b
        assert r.json()["frigate"]["needs_attention"] is False
        assert server.received == []
        assert run_test()["code"] == "verified" and server.received
    finally:
        server.close()


def test_frigate_sign_in_refused_is_auth_failed(client, admin, monkeypatch):
    put_fr(client, admin, username="lumogis", password="wrong")
    monkeypatch.setattr(
        FrigateClient, "default_transport", httpx.MockTransport(lambda r: httpx.Response(401))
    )
    assert client.post(f"{BASE}/frigate/test", headers=admin).json()["code"] == "auth_failed"


# --- the generic credential routers ----------------------------------------------------


@pytest.mark.parametrize("connector", ["homeassistant", "frigate"])
def test_generic_routers_refuse_the_house_connectors(client, admin, member, connector):
    for headers, url in (
        (member, f"/api/v1/me/connector-credentials/{connector}"),
        (admin, f"/api/v1/admin/connector-credentials/household/{connector}"),
        (admin, f"/api/v1/admin/connector-credentials/system/{connector}"),
    ):
        r = client.put(
            url, json={"payload": {"base_url": fakes.HA_URL, "token": fakes.TOKEN}}, headers=headers
        )
        assert r.status_code == 422 and r.json()["detail"]["code"] == "use_house_admin", url
        assert client.delete(url, headers=headers).status_code == 422
    r = client.post(f"/api/v1/me/connector-credentials/{connector}/test", headers=member)
    assert r.status_code == 422


def test_registry_listing_hides_the_house_connectors(client, member):
    r = client.get("/api/v1/me/connector-credentials/registry", headers=member)
    assert r.status_code == 200
    body = r.json()
    rows = body if isinstance(body, list) else next(v for v in body.values() if isinstance(v, list))
    assert rows and not {"homeassistant", "frigate"} & {c["id"] for c in rows}
