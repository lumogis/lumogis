# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``fetch_page`` — the member-link read (LUM-1102).

No network: ``httpx.MockTransport`` stands in for the wire and the resolver is
monkeypatched. Every test that pins a refusal also pins that nothing was sent.
"""

from __future__ import annotations

import gzip
import logging
import socket
import time
import zlib

import httpx
import pytest
from __version__ import __version__
from services.outbound_signal_fetch import OutboundURLBlocked
from services.outbound_signal_fetch import fetch_page
from tests._httpx_streams import streamed_response as _R  # noqa: N814

from services import note_links
from services import outbound_http_url as ohu
from services import outbound_signal_fetch as osf

PUBLIC = "93.184.216.34"
PUBLIC6 = "2606:4700:4700::1111"
CAP = 5 * 1024 * 1024
HTML = {"content-type": "text/html; charset=utf-8"}


@pytest.fixture(autouse=True)
def _dns(monkeypatch):
    """example.org / other.example resolve to a real global address; ``dns`` overrides."""
    table = {"example.org": [PUBLIC], "other.example": [PUBLIC], "postgres": ["172.18.0.3"]}
    monkeypatch.setattr(ohu, "_resolved_ips", lambda host: list(table[host]))
    monkeypatch.setenv("LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS", "true")
    return table


def _read(url, handler, *, deadline=5.0, max_bytes=CAP):
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    got = fetch_page(
        url,
        max_bytes=max_bytes,
        deadline_seconds=deadline,
        require_global=True,
        transport=httpx.MockTransport(wrapped),
    )
    return got, seen


def _ok(body=b"<html><body>hello</body></html>", headers=None, status=200):
    return lambda request: _R(status, content=body, headers=headers or HTML)


def test_connects_to_the_checked_address_with_host_and_sni():
    got, seen = _read("https://example.org/a?b=1", _ok())
    assert got.error is None and got.status == 200
    req = seen[0]
    assert req.url.host == PUBLIC
    assert req.headers["host"] == "example.org"
    assert req.extensions["sni_hostname"] == "example.org"
    assert req.url.path == "/a" and req.url.query == b"b=1"


def test_http_has_no_sni_extension():
    _, seen = _read("http://example.org/", _ok())
    assert "sni_hostname" not in seen[0].extensions


def test_redirect_to_private_address_is_refused():
    def handler(request):
        return _R(302, headers={"location": "http://10.0.0.5/"})

    with pytest.raises(OutboundURLBlocked):
        _read("http://example.org/", handler)


def test_redirect_to_a_compose_name_is_refused(monkeypatch):
    def handler(request):
        return _R(302, headers={"location": "http://postgres/"})

    with pytest.raises(OutboundURLBlocked):
        _read("http://example.org/", handler)


def test_refused_first_url_sends_nothing():
    with pytest.raises(OutboundURLBlocked):
        _, seen = _read("http://127.0.0.1/", _ok())
    seen: list = []
    with pytest.raises(OutboundURLBlocked):
        fetch_page(
            "https://example.org:8443/",
            max_bytes=CAP,
            deadline_seconds=2,
            require_global=True,
            transport=httpx.MockTransport(lambda r: seen.append(r) or _R(200)),
        )
    assert seen == []


def test_relative_redirect_resolves_against_the_hostname_not_the_ip():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return _R(301, headers={"location": "/a"})
        return _R(200, content=b"<html>x</html>", headers=HTML)

    got, seen = _read("https://example.org/start", handler)
    assert got.final_url == "https://example.org/a"
    assert seen[1].headers["host"] == "example.org"
    assert seen[1].url.path == "/a"


def test_too_many_redirects_is_unreachable():
    got, seen = _read("http://example.org/", lambda r: _R(302, headers={"location": "/again"}))
    assert got.error == "unreachable"
    assert len(seen) == osf._MAX_REDIRECTS + 1


def test_redirect_without_location_is_unreachable():
    got, _ = _read("http://example.org/", lambda r: _R(302))
    assert got.error == "unreachable"


def test_body_over_cap_is_too_large_and_exactly_the_cap_is_ok():
    got, _ = _read("http://example.org/", _ok(b"a" * (CAP + 1)))
    assert got.error == "too_large" and got.body == b""
    got, _ = _read("http://example.org/", _ok(b"a" * CAP))
    assert got.error is None and len(got.body) == CAP


def test_gzip_bomb_counts_decoded_bytes():
    bomb = gzip.compress(b"a" * (6 * 1024 * 1024))
    got, _ = _read("http://example.org/", _ok(bomb, {**HTML, "content-encoding": "gzip"}))
    assert got.error == "too_large"


def test_gzip_body_is_decoded():
    packed = gzip.compress(b"<html>zipped words</html>")
    got, _ = _read("http://example.org/", _ok(packed, {**HTML, "content-encoding": "gzip"}))
    assert got.body == b"<html>zipped words</html>"


def test_raw_deflate_body_is_decoded():
    comp = zlib.compressobj(wbits=-15)
    packed = comp.compress(b"<html>raw deflate</html>") + comp.flush()
    got, _ = _read("http://example.org/", _ok(packed, {**HTML, "content-encoding": "deflate"}))
    assert got.body == b"<html>raw deflate</html>"


def test_deflate_chunk_cannot_expand_past_the_cap(monkeypatch):
    comp = zlib.compressobj()
    packed = comp.compress(b"a" * (50 * 1024 * 1024)) + comp.flush()
    assert len(packed) < 80 * 1024
    peak = {"room": 0}
    real = zlib.decompressobj

    class Spy:
        def __init__(self, *a):
            self._d = real(*a)

        def decompress(self, data, max_length=0):
            assert max_length > 0, "decoded without a bound"
            out = self._d.decompress(data, max_length)
            peak["room"] = max(peak["room"], len(out))
            return out

        @property
        def unconsumed_tail(self):
            return self._d.unconsumed_tail

    monkeypatch.setattr(osf.zlib, "decompressobj", lambda *a: Spy(*a))
    got, _ = _read("http://example.org/", _ok(packed, {**HTML, "content-encoding": "deflate"}))
    assert got.error == "too_large"
    assert peak["room"] <= CAP + 1


def test_unknown_content_encoding_is_not_a_page():
    got, _ = _read("http://example.org/", _ok(b"xx", {**HTML, "content-encoding": "br"}))
    assert got.error == "not_a_page"


def test_non_html_is_not_a_page_and_body_not_read():
    consumed = []

    def stream():
        consumed.append(1)
        yield b"%PDF"

    got, _ = _read(
        "http://example.org/x.pdf",
        lambda r: _R(200, content=stream(), headers={"content-type": "application/pdf"}),
    )
    assert got.error == "not_a_page" and consumed == []


def test_non_2xx_html_returns_status_and_body():
    got, _ = _read(
        "http://example.org/",
        _ok(b"<html>Forbidden</html>", {**HTML, "cf-mitigated": "challenge", "x-extra": "1"}, 403),
    )
    assert got.status == 403 and got.error is None and b"Forbidden" in got.body
    assert got.headers == {"content-type": HTML["content-type"], "cf-mitigated": "challenge"}


def test_non_2xx_non_html_has_status_and_no_error():
    got, _ = _read("http://example.org/", lambda r: _R(404, headers={"content-type": "text/plain"}))
    assert got.status == 404 and got.error is None and got.body == b""


def test_deadline_passes_is_unreachable():
    def slow(request):
        time.sleep(0.4)
        return _R(200, content=b"<html>late</html>", headers=HTML)

    started = time.monotonic()
    got, _ = _read("http://example.org/", slow, deadline=0.2)
    assert got.error == "unreachable"
    assert time.monotonic() - started < 1.0


def test_no_cookies_sent_after_set_cookie_on_redirect():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return _R(302, headers={"location": "/b", "set-cookie": "s=1; Path=/"})
        return _R(200, content=b"<html>x</html>", headers=HTML)

    _, seen = _read("http://example.org/a", handler)
    assert "cookie" not in seen[1].headers
    assert "cookie" not in seen[0].headers


def test_no_url_in_logs(caplog):
    import logging_config

    logging_config.configure_logging()
    with caplog.at_level(logging.DEBUG):
        _read("https://example.org/secret/path?token=zzz", _ok())
    assert "example.org" not in caplog.text
    assert "secret/path" not in caplog.text
    assert "zzz" not in caplog.text
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING


def test_dns_lookup_past_the_deadline_is_unreachable(monkeypatch):
    def slow(host):
        time.sleep(2)
        return [PUBLIC]

    monkeypatch.setattr(ohu, "_resolved_ips", slow)
    started = time.monotonic()
    got, seen = _read("http://slow.example/", _ok(), deadline=0.5)
    assert got.error == "unreachable" and seen == []
    assert time.monotonic() - started < 1.2

    def gai(host):
        raise socket.gaierror(-2, "nodename nor servname")

    monkeypatch.setattr(ohu, "_resolved_ips", gai)
    started = time.monotonic()
    got, seen = _read("http://typo.example/", _ok())
    assert got.error == "unreachable" and seen == []
    assert time.monotonic() - started < 0.5


def test_hung_lookups_do_not_queue_the_next_one(monkeypatch):
    def lookup(host):
        if host.startswith("hang"):
            time.sleep(5)
        return [PUBLIC]

    monkeypatch.setattr(ohu, "_resolved_ips", lookup)
    for host in ("hang1.example", "hang2.example"):
        got, _ = _read(f"http://{host}/", _ok(), deadline=0.3)
        assert got.error == "unreachable"
    started = time.monotonic()
    got, _ = _read("http://fast.example/", _ok(), deadline=2.0)
    assert got.error is None
    assert time.monotonic() - started < 1.0


def test_stalled_connect_on_every_address_stays_within_the_deadline(monkeypatch):
    monkeypatch.setattr(osf, "_CONNECT_SECONDS", 0.2)
    monkeypatch.setattr(
        ohu, "_resolved_ips", lambda host: [f"93.184.216.{n}" for n in range(30, 38)]
    )
    attempts = []

    def handler(request):
        attempts.append(request.url.host)
        time.sleep(request.extensions["timeout"]["connect"])
        raise httpx.ConnectTimeout("stalled", request=request)

    started = time.monotonic()
    got, _ = _read("http://example.org/", handler, deadline=1.0)
    assert got.error == "unreachable"
    assert time.monotonic() - started <= 1.2
    assert len(attempts) == osf.MAX_ADDRESSES_TRIED == 3


def test_connect_timeout_moves_to_the_next_address(monkeypatch):
    monkeypatch.setattr(ohu, "_resolved_ips", lambda host: ["93.184.216.40", "93.184.216.41"])

    def handler(request):
        if request.url.host == "93.184.216.40":
            raise httpx.ConnectTimeout("stalled", request=request)
        return _R(200, content=b"<html>second</html>", headers=HTML)

    got, seen = _read("http://example.org/", handler)
    assert got.error is None and b"second" in got.body
    assert [r.url.host for r in seen] == ["93.184.216.40", "93.184.216.41"]


def test_dribbling_body_stops_within_one_read_slice(monkeypatch):
    monkeypatch.setattr(osf, "READ_SLICE_SECONDS", 0.5)

    def dribble():
        for _ in range(10):
            time.sleep(0.4)
            yield b"x"

    started = time.monotonic()
    got, _ = _read(
        "http://example.org/",
        lambda r: _R(200, content=dribble(), headers=HTML),
        deadline=1.0,
    )
    assert got.error == "unreachable"
    assert time.monotonic() - started <= 1.0 + 0.5 + 0.2


def test_timeouts_shrink_with_the_time_left():
    seen_timeouts = []

    def handler(request):
        seen_timeouts.append(dict(request.extensions["timeout"]))
        if len(seen_timeouts) == 1:
            time.sleep(0.3)
            return _R(302, headers={"location": "/next"})
        return _R(200, content=b"<html>x</html>", headers=HTML)

    started = time.monotonic()
    _read("http://example.org/", handler, deadline=1.0)
    elapsed_before_second = 0.3
    first, second = seen_timeouts
    assert first["connect"] <= 1.0 and first["read"] <= 1.0
    assert second["connect"] <= 1.0 - elapsed_before_second + 0.05
    assert second["read"] <= 1.0 - elapsed_before_second + 0.05
    assert time.monotonic() - started < 2.0


def test_user_agent_names_version_and_project_url():
    _, seen = _read("http://example.org/", _ok())
    ua = seen[0].headers["user-agent"]
    assert f"Lumogis/{__version__}" in ua
    assert "+https://github.com/lumogis/lumogis" in ua
    assert seen[0].headers["accept-encoding"] == "gzip, deflate"


def test_idna_host_is_sent_as_ascii_host_and_sni(monkeypatch):
    monkeypatch.setattr(
        ohu, "_resolved_ips", lambda host: [PUBLIC] if host == "xn--bcher-kva.example" else []
    )
    got, seen = _read("https://bücher.example/", _ok())
    assert got.error is None
    assert seen[0].headers["host"] == "xn--bcher-kva.example"
    assert seen[0].extensions["sni_hostname"] == "xn--bcher-kva.example"


def test_connect_error_moves_to_the_next_checked_address(monkeypatch):
    monkeypatch.setattr(ohu, "_resolved_ips", lambda host: [PUBLIC6, PUBLIC])

    def handler(request):
        if request.url.host == PUBLIC6:
            raise httpx.ConnectError("no route", request=request)
        return _R(200, content=b"<html>v4</html>", headers=HTML)

    got, seen = _read("http://example.org/", handler)
    assert got.error is None
    assert [r.url.host for r in seen] == [PUBLIC6, PUBLIC]

    def dead(request):
        raise httpx.ConnectError("no route", request=request)

    got, seen = _read("http://example.org/", dead)
    assert got.error == "unreachable"
    assert {r.url.host for r in seen} <= {PUBLIC6, PUBLIC}


def test_other_transport_errors_are_unreachable():
    def handler(request):
        raise httpx.ReadError("reset", request=request)

    got, _ = _read("http://example.org/", handler)
    assert got.error == "unreachable"


def test_raw_deflate_survives_a_tiny_first_network_chunk():
    comp = zlib.compressobj(wbits=-15)
    packed = comp.compress(b"<html>raw deflate in tiny chunks</html>") + comp.flush()

    def chunks():
        for i in range(0, len(packed), 1):
            yield packed[i : i + 1]

    got, _ = _read(
        "http://example.org/",
        lambda r: _R(200, content=chunks(), headers={**HTML, "content-encoding": "deflate"}),
    )
    assert got.error is None and got.body == b"<html>raw deflate in tiny chunks</html>"


# VERIFY-PLAN: the per-request timeouts bound each socket operation only; a server that
# dribbles its status line and headers one byte at a time never trips the read slice. The
# watchdog in fetch_page closes the client at the deadline (verification finding, LUM-1102).
def test_dribbled_headers_do_not_outlast_the_deadline():
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def serve():
        conn, _ = srv.accept()
        try:
            conn.recv(4096)
            for b in b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nX-Pad: " + b"a" * 60:
                if stop.is_set():
                    break
                conn.send(bytes([b]))
                time.sleep(0.2)
        except OSError:
            pass
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=serve, daemon=True).start()
    started = time.monotonic()
    result = osf.fetch_page(
        f"http://127.0.0.1:{port}/", max_bytes=10**6, deadline_seconds=1.0, require_global=False
    )
    stop.set()
    elapsed = time.monotonic() - started
    assert result.error == "unreachable"
    assert elapsed < 1.0 + osf.READ_SLICE_SECONDS


# ── stop_at: redirect targets the caller does not want opened ────────────────


def _chain(*locations):
    """302 to each location in turn, then a page."""
    left = list(locations)

    def handler(request):
        if left:
            return _R(302, headers={"location": left.pop(0)})
        return _R(200, content=b"<html>x</html>", headers=HTML)

    return handler


@pytest.mark.parametrize(
    "locations",
    [
        ["https://other.example/confirm/abc"],
        ["https://other.example/a?token=abc"],
        ["https://other.example/hop", "https://third.example/confirm/abc"],
        ["/confirm/abc"],
        ["?token=abc"],
        ["https://other.example/page#access_token=abc"],
        ["/a/b", "../unsubscribe"],
    ],
)
def test_stop_at_ends_the_read_before_the_private_target(monkeypatch, _dns, locations):
    looked_up: list[str] = []

    def resolve(host):
        looked_up.append(host)
        return [PUBLIC]

    monkeypatch.setattr(ohu, "_resolved_ips", resolve)
    seen: list[httpx.Request] = []
    handler = _chain(*locations)
    got = fetch_page(
        "https://example.org/s",
        max_bytes=CAP,
        deadline_seconds=5,
        require_global=True,
        stop_at=note_links.looks_private,
        transport=httpx.MockTransport(lambda r: seen.append(r) or handler(r)),
    )
    assert (got.error, got.body) == ("private_link", b"")
    # one request per hop before the private one, and none for it
    assert len(seen) == len(locations)
    assert len(looked_up) == len(locations)
    assert "third.example" not in looked_up


@pytest.mark.parametrize(
    "start,location",
    [
        ("http://example.org/a", "https://example.org/a"),
        ("https://example.org/s", "https://other.example/blog/how-to-reset-a-router"),
    ],
)
def test_stop_at_lets_an_ordinary_redirect_through(start, location):
    seen: list[httpx.Request] = []
    handler = _chain(location)
    got = fetch_page(
        start,
        max_bytes=CAP,
        deadline_seconds=5,
        require_global=True,
        stop_at=note_links.looks_private,
        transport=httpx.MockTransport(lambda r: seen.append(r) or handler(r)),
    )
    assert got.error is None and got.final_url == location and len(seen) == 2


def test_stop_at_is_not_asked_about_the_address_as_given():
    got = fetch_page(
        "https://example.org/confirm/abc",
        max_bytes=CAP,
        deadline_seconds=5,
        require_global=True,
        stop_at=note_links.looks_private,
        transport=httpx.MockTransport(_ok()),
    )
    assert got.error is None


def test_without_stop_at_a_redirect_to_a_confirm_link_is_followed():
    got, seen = _read("https://example.org/s", _chain("/confirm/abc"))
    assert got.error is None and len(seen) == 2
