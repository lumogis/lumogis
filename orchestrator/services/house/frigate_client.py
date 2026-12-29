# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Frigate over HTTP: events and their pictures, the camera list, sign-in and the certificate pin.

Frigate's own UI signs in with ``POST /api/login`` and keeps the JWT in the
``frigate_token`` cookie; so does this client. With no username there is no sign-in
(port 5000, auth off). A self-signed certificate is trusted only when its SHA-256
fingerprint was confirmed by an admin: every request then uses a context that accepts
exactly that certificate. Verification is never switched off, except in
:func:`_fetch_unverified_certificate`, whose only output is bytes to fingerprint.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import socket
import ssl
import threading
import time
from urllib.parse import urlparse

import httpx
from services.capped_body import BodyDeadline
from services.capped_body import BodyTooLarge
from services.capped_body import read_capped_body
from services.house import connection
from services.house.connection import FrigateConnection
from services.house.errors import HouseReadError

_log = logging.getLogger(__name__)

MAX_BODY = 8 * 1024 * 1024
EVENT_LIMIT = 200
REFUSAL_TTL_SEC = 300.0
JWT_REFRESH_MARGIN_SEC = 60.0
JWT_DEFAULT_LIFETIME_SEC = 600.0
CERT_TIMEOUT_SEC = 5.0
_CONNECT_SEC = 3.0
_READ_SEC = 8.0

_lock = threading.Lock()
# One sign-in at a time: Frigate limits them, and its 429 would block the address for every read.
_login_lock = threading.Lock()
_jwt: dict[tuple[str, str], tuple[float, str]] = {}  # (base_url, user) -> (valid until, token)
_refused: dict[
    tuple[str, str], tuple[float, str]
] = {}  # -> (until, "sign_in_refused"|"rate_limited")


def _clear() -> None:
    with _lock:
        _jwt.clear()
        _refused.clear()


connection.register_cache_clearer(_clear)


def pinned_ssl_context(pem: str) -> ssl.SSLContext:
    """A context that accepts exactly the pinned certificate (leaf or CA) and nothing else.

    ``VERIFY_X509_PARTIAL_CHAIN`` lets a non-CA leaf be its own trust anchor;
    ``VERIFY_X509_STRICT`` is cleared because Python 3.13 sets it by default and strict mode
    refuses many self-signed certificates for missing extensions. The pin, not the
    extensions, is the trust decision.
    """
    ctx = ssl.create_default_context(cadata=pem)
    ctx.check_hostname = False
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _fetch_unverified_certificate(
    address: str, port: int, server_hostname: str | None = None
) -> tuple[str, str]:
    """``(PEM, SHA-256 hex)`` of the certificate *address* presents. Verification is off here.

    The only place in this package where it is, because the only output is bytes for the
    admin to confirm. Same shape as ``home_dns.service.probe_certificate``.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((address, port), timeout=CERT_TIMEOUT_SEC) as raw:
        with ctx.wrap_socket(raw, server_hostname=server_hostname) as tls:
            der = tls.getpeercert(binary_form=True)
    if not der:
        raise HouseReadError("tls")
    return ssl.DER_cert_to_PEM_cert(der), hashlib.sha256(der).hexdigest()


class _RecordingResolver:
    """Remembers what the URL check resolved, so the connect uses that answer (no second lookup)."""

    def __init__(self, inner):
        self._inner = inner
        self.ips: list[str] = []

    def __call__(self, hostname: str) -> list[str]:
        self.ips = list(self._inner(hostname))
        return self.ips


def fetch_certificate(base_url: str) -> tuple[str, str]:
    """The certificate of an ``https://`` base URL, fetched at the address the check accepted."""
    from services.outbound_http_url import bounded_resolver
    from services.outbound_http_url import validate_outbound_connector_base_url

    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise HouseReadError("invalid_url")
    rec = _RecordingResolver(bounded_resolver(time.monotonic() + CERT_TIMEOUT_SEC))
    try:
        validate_outbound_connector_base_url(base_url, resolve_host=rec)
    except Exception:  # noqa: BLE001 — policy refusal or resolver deadline
        raise HouseReadError("invalid_url") from None
    host = parsed.hostname
    address = rec.ips[0] if rec.ips else host  # a literal IP is never resolved
    try:
        return _fetch_unverified_certificate(address, parsed.port or 443, host)
    except HouseReadError:
        raise
    except (OSError, ssl.SSLError):
        raise HouseReadError("unreachable") from None


def _jwt_expiry(token: str) -> float:
    """Seconds this JWT is good for, read unverified from its payload; 10 minutes if absent."""
    try:
        part = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        exp = payload.get("exp")
        if isinstance(exp, (int, float)):
            return max(0.0, float(exp) - time.time())
    except Exception:  # noqa: BLE001 — not a JWT we can read: use the default
        pass
    return JWT_DEFAULT_LIFETIME_SEC


class FrigateClient:
    """Reads for one Frigate connection. ``transport`` is injectable for tests."""

    #: Tests set this (``httpx.MockTransport``) to reach every client the service builds.
    default_transport: httpx.BaseTransport | None = None

    def __init__(self, conn: FrigateConnection, *, transport: httpx.BaseTransport | None = None):
        self._conn = conn
        self._transport = transport if transport is not None else type(self).default_transport

    def __repr__(self) -> str:
        return "FrigateClient(<redacted>)"

    # -- plumbing -----------------------------------------------------------------------

    @property
    def _pinned(self) -> bool:
        return bool(self._conn.tls_cert_pem) and self._conn.base_url.startswith("https://")

    def _client(self, remaining: float | None) -> httpx.Client:
        read = _READ_SEC if remaining is None else max(0.5, min(_READ_SEC, remaining))
        kwargs: dict = {}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        elif self._pinned:
            kwargs["verify"] = pinned_ssl_context(self._conn.tls_cert_pem)
        return httpx.Client(
            base_url=self._conn.base_url,
            timeout=httpx.Timeout(connect=_CONNECT_SEC, read=read, write=read, pool=_CONNECT_SEC),
            follow_redirects=False,
            **kwargs,
        )

    def _key(self) -> tuple[str, str]:
        return (self._conn.base_url, self._conn.username or "")

    def _login(self, remaining: float | None) -> str | None:
        """Sign in (when a username is set); the JWT is cached until just before it expires."""
        if not self._conn.username:
            return None
        token = self._cached_token()
        if token:
            return token
        started = time.monotonic()
        wait = _CONNECT_SEC + _READ_SEC if remaining is None else max(0.0, remaining)
        if not _login_lock.acquire(timeout=wait):
            raise HouseReadError("deadline")
        try:
            # Whoever held the lock may have signed in, or been refused, in the meantime.
            token = self._cached_token()
            if token:
                return token
            if remaining is not None:
                remaining -= time.monotonic() - started
            return self._sign_in(remaining)
        finally:
            _login_lock.release()

    def _cached_token(self) -> str | None:
        """The cached JWT, or None; raises while a refused sign-in is still remembered."""
        key = self._key()
        now = time.monotonic()
        with _lock:
            refused = _refused.get(key)
            if refused and now < refused[0]:
                raise HouseReadError(refused[1])
            hit = _jwt.get(key)
            return hit[1] if hit and now < hit[0] else None

    def _sign_in(self, remaining: float | None) -> str:
        """``POST /api/login``; the caller holds the sign-in lock."""
        try:
            with self._client(remaining) as client:
                resp = client.post(
                    "/api/login",
                    json={"user": self._conn.username, "password": self._conn.password or ""},
                )
        except ssl.SSLError:
            self._tls_failed()
            raise HouseReadError("tls") from None
        except httpx.HTTPError as exc:
            self._raise_for_transport(exc)
        if resp.status_code in (401, 403):
            self._refuse("sign_in_refused")
        if resp.status_code == 429:
            self._refuse("rate_limited")
        if resp.status_code != 200:
            raise HouseReadError("bad_response")
        token = resp.cookies.get("frigate_token")
        if not token:
            raise HouseReadError("bad_response")
        with _lock:
            _jwt[self._key()] = (
                time.monotonic() + max(0.0, _jwt_expiry(token) - JWT_REFRESH_MARGIN_SEC),
                token,
            )
        return token

    def _drop_token(self, token: str) -> None:
        """Forget *token*, unless another read has signed in again since it was sent."""
        with _lock:
            hit = _jwt.get(self._key())
            if hit and hit[1] == token:
                del _jwt[self._key()]

    def _refuse(self, code: str) -> None:
        with _lock:
            _refused[self._key()] = (time.monotonic() + REFUSAL_TTL_SEC, code)
        _log.warning("house: Frigate sign-in answered %s", code)
        raise HouseReadError(code)

    def _tls_failed(self) -> None:
        if self._pinned:
            connection.set_frigate_needs_attention(True)
        _log.warning("house: Frigate certificate check failed")

    def _raise_for_transport(self, exc: Exception):
        cause = exc
        while cause is not None and not isinstance(cause, ssl.SSLError):
            cause = cause.__cause__ or cause.__context__
        if cause is not None:
            self._tls_failed()
            raise HouseReadError("tls") from None
        _log.warning("house: Frigate read failed (%s)", type(exc).__name__)
        raise HouseReadError("unreachable") from None

    def _get(self, path: str, params: dict | None = None, *, deadline: float | None = None):
        body = self._get_bytes(path, params, deadline=deadline)
        try:
            return json.loads(body)
        except ValueError:
            raise HouseReadError("bad_response") from None

    def _get_bytes(
        self,
        path: str,
        params: dict | None = None,
        *,
        deadline: float | None = None,
        max_bytes: int = MAX_BODY,
    ) -> bytes:
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining < 1.0:
            raise HouseReadError("deadline")
        for attempt in (0, 1):
            token = self._login(remaining)
            headers = {"Cookie": f"frigate_token={token}"} if token else {}
            try:
                with self._client(remaining) as client:
                    with client.stream("GET", path, params=params, headers=headers) as resp:
                        status = resp.status_code
                        if status == 401 and token and attempt == 0:
                            self._drop_token(token)
                            continue  # one re-login, then the error stands
                        if status in (401, 403):
                            raise HouseReadError("auth")
                        if status == 404:
                            raise HouseReadError("not_found")
                        if status != 200:
                            raise HouseReadError("bad_response")
                        body = read_capped_body(resp, max_bytes=max_bytes, deadline=deadline)
            except HouseReadError:
                raise
            except BodyTooLarge:
                raise HouseReadError("too_large") from None
            except BodyDeadline:
                raise HouseReadError("deadline") from None
            except httpx.HTTPError as exc:
                self._raise_for_transport(exc)
            connection.set_frigate_needs_attention(False)
            return body
        raise HouseReadError("auth")

    # -- reads --------------------------------------------------------------------------

    def version(self, *, deadline: float | None = None) -> str:
        """``GET /api/version`` (plain text, not JSON)."""
        remaining = None if deadline is None else deadline - time.monotonic()
        token = self._login(remaining)
        headers = {"Cookie": f"frigate_token={token}"} if token else {}
        try:
            with self._client(remaining) as client:
                with client.stream("GET", "/api/version", headers=headers) as resp:
                    if resp.status_code in (401, 403):
                        raise HouseReadError("auth")
                    if resp.status_code != 200:
                        raise HouseReadError("bad_response")
                    body = read_capped_body(resp, max_bytes=4096, deadline=deadline)
        except HouseReadError:
            raise
        except (BodyTooLarge, BodyDeadline):
            raise HouseReadError("bad_response") from None
        except httpx.HTTPError as exc:
            self._raise_for_transport(exc)
        return body.decode("utf-8", "replace").strip()[:64]

    def events(
        self,
        after: float,
        before: float,
        cameras: list[str] | None = None,
        labels: list[str] | None = None,
        limit: int = EVENT_LIMIT,
        *,
        deadline: float | None = None,
    ) -> list[dict]:
        """``GET /api/events`` (newest first); thumbnails are never requested."""
        params: dict[str, str] = {
            "after": f"{after:.3f}",
            "before": f"{before:.3f}",
            "limit": str(limit),
            "include_thumbnails": "0",
        }
        if cameras:
            params["cameras"] = ",".join(cameras)
        if labels:
            params["labels"] = ",".join(labels)
        data = self._get("/api/events", params, deadline=deadline)
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        return [e for e in data if isinstance(e, dict)]

    def event(self, event_id: str, *, deadline: float | None = None) -> dict:
        """``GET /api/events/<id>``. The caller has checked the id's shape."""
        data = self._get(f"/api/events/{event_id}", deadline=deadline)
        if not isinstance(data, dict):
            raise HouseReadError("bad_response")
        return data

    def event_image(self, event_id: str, *, deadline: float | None = None, max_bytes: int) -> bytes:
        """The event's snapshot, else (a camera with snapshots off has none) its thumbnail."""
        path = f"/api/events/{event_id}"
        try:
            return self._get_bytes(f"{path}/snapshot.jpg", deadline=deadline, max_bytes=max_bytes)
        except HouseReadError as exc:
            if exc.code != "not_found":
                raise
        return self._get_bytes(f"{path}/thumbnail.jpg", deadline=deadline, max_bytes=max_bytes)

    def known_cameras(self, *, deadline: float | None = None) -> tuple[list[str], str]:
        """Camera names and where they came from: ``config``, else ``recent_events``."""
        try:
            cfg = self._get("/api/config", deadline=deadline)
            cams = cfg.get("cameras") if isinstance(cfg, dict) else None
            if isinstance(cams, dict) and cams:
                return sorted(str(k) for k in cams), "config"
        except HouseReadError as exc:
            if exc.code in ("unreachable", "tls", "sign_in_refused", "rate_limited", "deadline"):
                raise
        now = time.time()
        events = self.events(now - 7 * 86400, now, deadline=deadline)
        return sorted(
            {e["camera"] for e in events if isinstance(e.get("camera"), str)}
        ), "recent_events"
