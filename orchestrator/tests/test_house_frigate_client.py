# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``FrigateClient``: sign-in, events, the certificate pin and what a refusal looks like."""

import ast
import base64
import datetime as dt
import json
import re
import socket
import ssl
import threading
import time
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from services.house import connection
from services.house import frigate_client
from services.house.errors import HouseReadError
from services.house.frigate_client import FrigateClient

from tests import _house_fakes as fakes


def make_client(fake, user="lumogis", **conn_kw):
    conn = connection.FrigateConnection(fakes.FR_URL, user, "pw", **conn_kw)
    return FrigateClient(conn, transport=httpx.MockTransport(fake))


def jwt(exp):
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


def test_login_sets_cookie_and_reuses_until_exp():
    fake = fakes.FakeFrigate(auth=True)
    c = make_client(fake)
    c.events(0, 10)
    c.events(0, 10)
    logins = [r for r in fake.requests if r.url.path == "/api/login"]
    assert len(logins) == 1
    assert json.loads(logins[0].content) == {"user": "lumogis", "password": "pw"}
    assert fake.requests[-1].headers["cookie"] == "frigate_token=a.b.c"


def test_no_username_no_login():
    fake = fakes.FakeFrigate()
    make_client(fake, user=None).events(0, 10)
    assert [r.url.path for r in fake.requests] == ["/api/events"]


def test_relogin_once_on_401_then_error_stands():
    calls = {"login": 0}

    def handler(req):
        if req.url.path == "/api/login":
            calls["login"] += 1
            return httpx.Response(200, headers={"set-cookie": "frigate_token=a.b.c"})
        return httpx.Response(401)

    c = make_client(handler)
    with pytest.raises(HouseReadError) as exc:
        c.events(0, 10)
    assert exc.value.code == "auth" and calls["login"] == 2


def test_clear_cache_drops_jwt():
    fake = fakes.FakeFrigate(auth=True)
    c = make_client(fake)
    c.events(0, 10)
    connection.clear_cache()
    c.events(0, 10)
    assert len([r for r in fake.requests if r.url.path == "/api/login"]) == 2


def test_login_refusal_cached_then_cleared():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(401 if req.url.path == "/api/login" else 200, json=[])

    c = make_client(handler)
    for _ in range(3):
        with pytest.raises(HouseReadError) as exc:
            c.events(0, 10)
        assert exc.value.code == "sign_in_refused"
    assert calls["n"] == 1  # one POST, not three
    connection.clear_cache()
    with pytest.raises(HouseReadError):
        c.events(0, 10)
    assert calls["n"] == 2


def test_login_429_is_rate_limited():
    c = make_client(lambda req: httpx.Response(429))
    with pytest.raises(HouseReadError) as exc:
        c.events(0, 10)
    assert exc.value.code == "rate_limited"


def test_a_late_401_for_an_old_token_keeps_the_newer_one():
    logins, sent, nested = [], [], []

    def handler(req):
        if req.url.path == "/api/login":
            logins.append(1)
            return httpx.Response(200, headers={"set-cookie": f"frigate_token=t{len(logins)}"})
        token = req.headers["cookie"]
        sent.append(token)
        if token != "frigate_token=t1":
            return httpx.Response(200, json=[])
        if not nested:  # another read finds t1 stale and signs in while this one is in flight
            nested.append(1)
            make_client(handler).events(0, 10)
        return httpx.Response(401)

    make_client(handler).events(0, 10)
    assert len(logins) == 2
    assert sent[-1] == "frigate_token=t2"


def test_waiting_for_another_sign_in_stops_at_the_deadline():
    fake = fakes.FakeFrigate(auth=True)
    with frigate_client._login_lock:
        with pytest.raises(HouseReadError) as exc:
            make_client(fake).version(deadline=time.monotonic() + 0.05)
    assert exc.value.code == "deadline" and fake.requests == []


def test_a_cached_token_does_not_wait_for_a_sign_in():
    fake = fakes.FakeFrigate(auth=True)
    c = make_client(fake)
    c.events(0, 10)
    with frigate_client._login_lock:
        assert c.version(deadline=time.monotonic() + 0.05)


def test_events_query_parameters():
    fake = fakes.FakeFrigate()
    make_client(fake, user=None).events(100.0, 200.0, ["driveway"], ["person"], 200)
    q = fake.requests[0].url.params
    assert q["after"] == "100.000" and q["before"] == "200.000" and q["limit"] == "200"
    assert q["include_thumbnails"] == "0" and q["cameras"] == "driveway" and q["labels"] == "person"


def test_jwt_expiry_read_unverified_with_default():
    import time

    assert 0 < frigate_client._jwt_expiry(jwt(time.time() + 300)) <= 300
    assert frigate_client._jwt_expiry("not-a-jwt") == frigate_client.JWT_DEFAULT_LIFETIME_SEC


def test_known_cameras_from_config_then_recent_events():
    fake = fakes.FakeFrigate(cameras=["driveway", "front_door"])
    assert make_client(fake, user=None).known_cameras() == (["driveway", "front_door"], "config")

    def no_config(req):
        if req.url.path == "/api/config":
            return httpx.Response(403)
        return fakes.FakeFrigate(
            events=[
                fakes.event("b_cam", "car", dt.datetime.now()),
                fakes.event("a_cam", "dog", dt.datetime.now()),
            ]
        )(req)

    assert make_client(no_config, user=None).known_cameras() == (
        ["a_cam", "b_cam"],
        "recent_events",
    )


def test_cap_over_8_mib_is_too_large():
    c = make_client(lambda r: httpx.Response(200, content=iter([b"x" * 65536] * 200)), user=None)
    with pytest.raises(HouseReadError) as exc:
        c.events(0, 10)
    assert exc.value.code == "too_large"


# --- the certificate pin ---------------------------------------------------------------


def make_cert(ca: bool):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "frigate.test")])
    now = dt.datetime.now(dt.timezone.utc)
    b = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("frigate.test")]), False)
    )
    if ca:
        b = b.add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
    cert = b.sign(key, hashes.SHA256())
    return (
        cert.public_bytes(serialization.Encoding.PEM).decode(),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    )


class TlsServer:
    """An in-process TLS listener presenting one certificate."""

    def __init__(self, tmp_path, pem, key):
        (tmp_path / "c.pem").write_text(pem)
        (tmp_path / "k.pem").write_text(key)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        self.received: list[bytes] = []  # the HTTP bytes each client sent after the handshake
        threading.Thread(target=self._serve, daemon=True).start()

    @staticmethod
    def _request(tls) -> bytes:
        """One whole request. A body left unread when the socket closes would reset the client."""
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = tls.recv(4096)
            if not chunk:
                return data
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        length = re.search(rb"content-length: *(\d+)", head, re.I)
        while length and len(body) < int(length[1]):
            chunk = tls.recv(4096)
            if not chunk:
                break
            body += chunk
        return head + b"\r\n\r\n" + body

    def _serve(self):
        while not self.stop:
            try:
                raw, _ = self.sock.accept()
            except OSError:
                return
            try:
                with self.ctx.wrap_socket(raw, server_side=True) as tls:
                    data = self._request(tls)
                    if not data:
                        continue  # a certificate fetch: the handshake and nothing else
                    self.received.append(data)
                    tls.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n"
                        b"Set-Cookie: frigate_token=a.b.c\r\n\r\n[]"
                    )
            except (ssl.SSLError, OSError):
                pass

    def close(self):
        self.stop = True
        self.sock.close()


def pinned_get(pem, port):
    ctx = frigate_client.pinned_ssl_context(pem)
    with httpx.Client(verify=ctx, timeout=5) as c:
        return c.get(f"https://127.0.0.1:{port}/").status_code


@pytest.mark.parametrize("ca", [True, False])
def test_pinned_context_accepts_the_pinned_cert_and_refuses_another(tmp_path, ca):
    pem_a, key_a = make_cert(ca)
    pem_b, key_b = make_cert(ca)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = TlsServer(tmp_path / "a", pem_a, key_a)
    b = TlsServer(tmp_path / "b", pem_b, key_b)
    try:
        assert pinned_get(pem_a, a.port) == 200  # self-signed leaf, with or without CA:TRUE
        with pytest.raises(httpx.ConnectError):
            pinned_get(pem_a, b.port)  # a different certificate: handshake refused
    finally:
        a.close()
        b.close()


def test_pinned_context_settings():
    pem, _ = make_cert(False)
    ctx = frigate_client.pinned_ssl_context(pem)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is False
    assert ctx.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
    assert not ctx.verify_flags & ssl.VERIFY_X509_STRICT  # Python 3.13 sets it by default


def test_fetch_certificate_returns_pem_and_sha256(tmp_path):
    pem, key = make_cert(False)
    srv = TlsServer(tmp_path, pem, key)
    try:
        got_pem, fp = frigate_client._fetch_unverified_certificate("127.0.0.1", srv.port)
    finally:
        srv.close()
    der = ssl.PEM_cert_to_DER_cert(got_pem)
    import hashlib

    assert fp == hashlib.sha256(der).hexdigest() and got_pem.strip() == pem.strip()


def test_fetch_certificate_connects_to_checked_address(monkeypatch):
    """The connect uses the answer the URL check got; there is no second lookup."""
    lookups, connects = [], []

    class R:
        def __init__(self, deadline):
            pass

        def __call__(self, host):
            lookups.append(host)
            return ["10.9.8.7"]

    import services.outbound_http_url as ohu

    monkeypatch.setattr(ohu, "bounded_resolver", lambda deadline: R(deadline))
    monkeypatch.setattr(
        frigate_client,
        "_fetch_unverified_certificate",
        lambda addr, port, host=None: connects.append((addr, port)) or ("PEM", "ab"),
    )
    assert frigate_client.fetch_certificate("https://cam.example.test:8971") == ("PEM", "ab")
    assert lookups == ["cam.example.test"] and connects == [("10.9.8.7", 8971)]


def test_tls_failure_on_pinned_connection_sets_attention_flag_then_clears():
    def boom(req):
        raise httpx.ConnectError("handshake") from ssl.SSLCertVerificationError("bad")

    conn = connection.FrigateConnection("https://10.0.0.6:8971", None, None, tls_cert_pem="PEM")
    c = FrigateClient(conn, transport=httpx.MockTransport(boom))
    with pytest.raises(HouseReadError) as exc:
        c.events(0, 10)
    assert exc.value.code == "tls" and connection.frigate_needs_attention()
    ok = FrigateClient(conn, transport=httpx.MockTransport(fakes.FakeFrigate()))
    ok.events(0, 10)
    assert not connection.frigate_needs_attention()


def test_no_verify_false_in_package():
    """TLS verification is never switched off, except where a certificate is only fingerprinted."""
    root = Path(frigate_client.__file__).parent
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "verify":
                assert not (isinstance(node.value, ast.Constant) and node.value.value is False), (
                    path
                )
            if isinstance(node, ast.Attribute) and node.attr in ("CERT_NONE", "CERT_OPTIONAL"):
                fn = next(
                    (
                        f
                        for f in ast.walk(tree)
                        if isinstance(f, ast.FunctionDef)
                        and f.lineno <= node.lineno <= (f.end_lineno or f.lineno)
                    ),
                    None,
                )
                assert fn is not None and fn.name == "_fetch_unverified_certificate", path


# --- one event and its picture (camera pictures in chat) ----------------------------------


def _one_event(**extra):
    ev = fakes.event("front_door", "person", dt.datetime(2026, 12, 23, 2, 14), **extra)
    return ev, fakes.FakeFrigate(events=[ev])


def test_get_still_parses_json_and_refuses_what_is_not_json():
    assert make_client(fakes.FakeFrigate(), user=None).events(0, 10) == []
    c = make_client(lambda req: httpx.Response(200, content=b"<html>"), user=None)
    with pytest.raises(HouseReadError) as exc:
        c.events(0, 10)
    assert exc.value.code == "bad_response"


def test_event_reads_one_event_and_refuses_another_shape():
    ev, fake = _one_event()
    assert make_client(fake, user=None).event(ev["id"]) == ev
    c = make_client(lambda req: httpx.Response(200, json=[ev]), user=None)
    with pytest.raises(HouseReadError) as exc:
        c.event(ev["id"])
    assert exc.value.code == "bad_response"


def test_event_image_takes_the_snapshot_and_asks_for_no_thumbnail():
    ev, fake = _one_event()
    body = make_client(fake, user=None).event_image(ev["id"], max_bytes=1000)
    assert body == fakes.JPEG + f"snapshot-{ev['id']}".encode()
    assert fake.paths() == [f"/api/events/{ev['id']}/snapshot.jpg"]


def test_event_image_falls_back_to_the_thumbnail_only_on_404():
    ev, fake = _one_event(has_snapshot=False)
    body = make_client(fake, user=None).event_image(ev["id"], max_bytes=1000)
    assert body == fakes.JPEG + f"thumb-{ev['id']}".encode()

    gone = make_client(fakes.FakeFrigate(), user=None)
    with pytest.raises(HouseReadError) as exc:
        gone.event_image(ev["id"], max_bytes=1000)
    assert exc.value.code == "not_found"

    seen = []

    def broken(req):
        seen.append(req.url.path)
        return httpx.Response(500)

    with pytest.raises(HouseReadError) as exc:
        make_client(broken, user=None).event_image(ev["id"], max_bytes=1000)
    assert exc.value.code == "bad_response"
    assert seen == [f"/api/events/{ev['id']}/snapshot.jpg"]


def test_event_image_is_capped():
    ev, fake = _one_event()
    with pytest.raises(HouseReadError) as exc:
        make_client(fake, user=None).event_image(ev["id"], max_bytes=5)
    assert exc.value.code == "too_large"


def test_event_image_signs_in_once_more_when_the_jwt_went_stale():
    ev, fake = _one_event()
    logins = []

    def stale_once(req):
        if req.url.path == "/api/login":
            logins.append(1)
        elif req.url.path.endswith("snapshot.jpg") and len(logins) == 1:
            return httpx.Response(401)
        return fake(req)

    assert make_client(stale_once).event_image(ev["id"], max_bytes=1000).startswith(fakes.JPEG)
    assert len(logins) == 2
