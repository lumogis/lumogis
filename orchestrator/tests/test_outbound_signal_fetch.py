# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Outbound policy for the RSS / web-page source class (LUM-838).

This class had no SSRF guard at all — not at detection, not at poll — while
connectors got `validate_outbound_connector_base_url` and IMAP got
`_validate_imap_host` plus a Squid tunnel. The gap was never argued for; it was
never looked at.

These tests are mostly **negative**: what must be refused, and — just as
important — what must still be allowed, because a guard that blocks a legitimate
LAN feed in a self-hosted product would be reverted within a week and take the
real protection with it.

The redirect cases matter most. Validating an entry URL while following
redirects blindly is a partial fix that reads like a complete one.
"""

from __future__ import annotations

import gzip
import threading
import time
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from services.outbound_signal_fetch import OutboundURLBlocked
from tests._httpx_streams import streamed_response

from services import outbound_http_url
from services import outbound_signal_fetch

_NAS = "192.168.1.20"
_PUBLIC = "93.184.216.34"


def fetch_text(url: str, **kwargs) -> str | None:
    """The body of an address saved from home, or from before the note."""
    return outbound_signal_fetch.fetch_from(url, allow_home=True, **kwargs).text


class _Resp:
    def __init__(self, status=200, text: str | bytes = "body", location=None):
        self.status_code = status
        self.text = text
        self.headers = {"location": location} if location else {}


def _name_url(request: httpx.Request) -> str:
    """The URL as a reader would write it: the Host header, not the pinned address."""
    return f"{request.url.scheme}://{request.headers['host']}{request.url.raw_path.decode()}"


@pytest.fixture
def net(monkeypatch):
    """Serve canned responses at the transport and record every URL actually fetched."""
    monkeypatch.setattr(
        outbound_http_url,
        "_resolved_ips",
        lambda host: [_NAS if host.endswith(".lan") else _PUBLIC],
    )
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "getproxies", dict)

    def _install(responses: dict[str, _Resp]):
        seen: list[str] = []

        def _handle(request: httpx.Request) -> httpx.Response:
            url = _name_url(request)
            seen.append(url)
            if url not in responses:
                raise httpx.ConnectError("no route")
            r = responses[url]
            # A stream, as a real transport hands one over: the bounded read cannot consume
            # an already-read response. Without a charset in Content-Type httpx decodes it
            # as UTF-8, which is what ``text=`` implied.
            content = r.text if isinstance(r.text, bytes) else r.text.encode("utf-8")
            return streamed_response(r.status_code, content=content, headers=r.headers)

        monkeypatch.setattr(
            outbound_signal_fetch, "_feed_transport", lambda: httpx.MockTransport(_handle)
        )
        return seen

    return _install


# --- what must be refused ---------------------------------------------------


@pytest.mark.parametrize(
    "url,why",
    [
        ("file:///etc/passwd", "non-http scheme"),
        ("ftp://example.com/feed.xml", "non-http scheme"),
        ("http://user:pw@example.com/feed", "credentials in the authority"),
        ("", "empty"),
        ("  https://example.com  ", "surrounding whitespace"),
    ],
)
def test_refused_urls_raise_rather_than_returning_none(url, why, net):
    """A refusal is a decision the product can explain; `None` means "did not
    answer". Collapsing them is how a blocked URL gets reported as "no feed
    found" and the user is told nothing they can act on."""
    seen = net({})
    with pytest.raises(OutboundURLBlocked):
        fetch_text(url, timeout=5)
    assert seen == [], f"{why}: must be refused before any request is made"


def test_a_metadata_address_is_refused_when_the_operator_turns_private_off(net, monkeypatch):
    monkeypatch.setenv("LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS", "false")
    seen = net({})
    with pytest.raises(OutboundURLBlocked):
        fetch_text("http://169.254.169.254/latest/meta-data/", timeout=5)
    assert seen == []


# --- what must still be allowed --------------------------------------------


def test_a_lan_feed_is_allowed_by_default(net):
    """For an admin's source. `LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS` defaults to true and this class
    keeps that shared default deliberately: watching an internal wiki or a LAN
    service's feed is ordinary in a self-hosted product, and a per-class
    divergence would be a fourth policy to reason about. The delta this guard
    closes is schemes, credentials and redirect hops — not LAN reach."""
    seen = net({"http://nas.lan/feed.xml": _Resp(text="<rss/>")})
    assert fetch_text("http://nas.lan/feed.xml", timeout=5) == "<rss/>"
    assert seen == ["http://nas.lan/feed.xml"]


def test_a_normal_fetch_returns_the_body(net):
    seen = net({"https://example.com/feed": _Resp(text="<rss>hi</rss>")})
    assert fetch_text("https://example.com/feed", timeout=5) == "<rss>hi</rss>"
    assert len(seen) == 1


# --- redirects: the half that a naive entry-only check misses ---------------


def test_a_redirect_to_a_blocked_target_is_refused(net):
    """The case entry-only validation cannot see.

    `https://harmless.example/r` passes any check you make at the door; the
    `Location` it returns is the request that actually matters.
    """
    seen = net(
        {
            "https://harmless.example/r": _Resp(302, location="http://169.254.169.254/"),
        }
    )
    with pytest.raises(OutboundURLBlocked):
        fetch_text("https://harmless.example/r", timeout=5)
    # The first hop was fetched — that is how we learned about the second — but
    # the blocked target never was.
    assert seen == ["https://harmless.example/r"]


def test_a_redirect_to_a_blocked_scheme_is_refused(net):
    seen = net({"https://harmless.example/r": _Resp(302, location="file:///etc/passwd")})
    with pytest.raises(OutboundURLBlocked):
        fetch_text("https://harmless.example/r", timeout=5)
    assert "file:///etc/passwd" not in seen


def test_an_ordinary_redirect_is_still_followed(net):
    """http→https upgrades and moved domains are normal for feeds. A guard that
    refused them would break real sources and buy nothing."""
    seen = net(
        {
            "http://example.com/feed": _Resp(301, location="https://example.com/feed"),
            "https://example.com/feed": _Resp(text="<rss/>"),
        }
    )
    assert fetch_text("http://example.com/feed", timeout=5) == "<rss/>"
    assert seen == ["http://example.com/feed", "https://example.com/feed"]


def test_a_relative_redirect_resolves_against_the_hop_it_came_from(net):
    """Relative `Location` headers are legal and common. Resolving them wrongly
    would either break real feeds or, worse, validate a different URL from the
    one fetched."""
    seen = net(
        {
            "https://example.com/old/feed": _Resp(302, location="/new/feed"),
            "https://example.com/new/feed": _Resp(text="<rss/>"),
        }
    )
    assert fetch_text("https://example.com/old/feed", timeout=5) == "<rss/>"
    assert seen[-1] == "https://example.com/new/feed"


def test_a_redirect_loop_terminates(net):
    seen = net({"https://example.com/a": _Resp(302, location="https://example.com/a")})
    assert fetch_text("https://example.com/a", timeout=5) is None
    assert len(seen) <= outbound_signal_fetch._MAX_REDIRECTS + 1


# --- non-2xx and transport failures are "did not answer", not "refused" -----


def test_a_404_is_not_an_answer_but_is_not_a_refusal_either(net):
    seen = net({"https://example.com/feed": _Resp(404, text="nope")})
    assert fetch_text("https://example.com/feed", timeout=5) is None
    assert seen == ["https://example.com/feed"]


def test_a_connection_error_returns_none(net):
    net({})
    assert fetch_text("https://unreachable.example/feed", timeout=5) is None


# --- the refusal must be legible at the route -------------------------------


def test_the_route_refuses_a_blocked_url_with_a_reason(monkeypatch):
    """`POST /sources` must say *why*, not fail downstream as "no feed found".

    A refused URL that surfaces as a generic detection miss tells the user
    nothing they can act on — they retype the same address and get the same
    nothing. This is the difference between a guard and a wall.
    """
    from contextlib import contextmanager

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)

    @contextmanager
    def _client():
        import main
        from fastapi.testclient import TestClient

        with TestClient(main.app) as c:
            yield c

    called: list[str] = []
    import routes.signals as signals_routes

    monkeypatch.setattr(signals_routes, "_detect_source", lambda u, **k: called.append(u))

    with _client() as client:
        resp = client.post("/sources", json={"url": "file:///etc/passwd", "confirm": False})

    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "source_url_not_allowed"
    assert "scheme" in resp.json()["detail"]["message"].lower()
    assert called == [], "detection must not run on a URL policy already refused"


# --- the internet may not lead Lumogis into the home network (LUM-914) --------

_AT_HOME = [
    "http://nas.lan/feed.xml",
    "http://127.0.0.1:6333/collections",
    "http://[::ffff:10.0.0.4]/",
    "http://100.101.102.103/",  # Tailscale; Python does not call it private
    "http://[fec0::1]/",  # old IPv6 site-local; nor this
]


def _feed_link(href: str) -> _Resp:
    link = f'<link rel="alternate" type="application/rss+xml" href="{href}">'
    return _Resp(text=f"<html><head>{link}</head></html>")


@pytest.mark.parametrize("url", _AT_HOME)
def test_a_site_outside_cannot_redirect_to_the_home_network(url, net):
    seen = net({"https://harmless.example/r": _Resp(302, location=url), url: _Resp()})
    with pytest.raises(OutboundURLBlocked, match="home network"):
        fetch_text("https://harmless.example/r", timeout=5)
    assert seen == ["https://harmless.example/r"]


@pytest.mark.parametrize("url", _AT_HOME)
def test_a_site_outside_cannot_name_a_feed_on_the_home_network(url, net):
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    seen = net({"https://harmless.example/": _feed_link(url), url: _Resp(text=_FEED)})
    with pytest.raises(OutboundURLBlocked, match="home network"):
        RSSSource.detect("https://harmless.example/")
    assert seen == ["https://harmless.example/"]


def test_a_home_page_may_redirect_and_link_within_the_home(net):
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    net(
        {
            "http://wiki.lan/": _Resp(302, location="http://nas.lan/start"),
            "http://nas.lan/start": _feed_link("http://feeds.lan/news"),
            "http://feeds.lan/news": _Resp(text=_FEED),
        }
    )
    assert "alternate" in fetch_text("http://wiki.lan/", timeout=5)
    feed_url, items, _ok, _home = RSSSource.detect("http://wiki.lan/")
    assert feed_url == "http://feeds.lan/news" and len(items) == 1


def test_there_is_no_way_home_again_after_leaving_it(net):
    net(
        {
            "http://wiki.lan/": _Resp(302, location="https://harmless.example/r"),
            "https://harmless.example/r": _Resp(302, location="http://nas.lan/"),
        }
    )
    with pytest.raises(OutboundURLBlocked, match="home network"):
        fetch_text("http://wiki.lan/", timeout=5)


def test_a_home_device_with_a_public_address_too_keeps_working(net, monkeypatch):
    """Some home routers give a device a private IPv4 and a public IPv6 address."""
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda h: [_NAS, "2606:4700::1"])
    net(
        {
            "http://nas.lan/": _Resp(302, location="https://nas.lan/login"),
            "https://nas.lan/login": _Resp(text="hello"),
        }
    )
    assert fetch_text("http://nas.lan/", timeout=5) == "hello"


def test_a_site_outside_cannot_redirect_to_a_name_with_both_addresses(net, monkeypatch):
    monkeypatch.setattr(
        outbound_http_url,
        "_resolved_ips",
        lambda h: [_NAS, _PUBLIC] if h == "mixed.example" else [_PUBLIC],
    )
    seen = net({"https://harmless.example/r": _Resp(302, location="http://mixed.example/")})
    tried: list[str] = []
    transport = outbound_signal_fetch._feed_transport

    def _tracking():
        inner = transport()

        def _handle(request):
            tried.append(request.url.host)
            return inner.handle_request(request)

        return httpx.MockTransport(_handle)

    monkeypatch.setattr(outbound_signal_fetch, "_feed_transport", _tracking)
    assert fetch_text("https://harmless.example/r", timeout=5) is None
    assert seen == ["https://harmless.example/r", "http://mixed.example/"]
    assert _NAS not in tried  # followed at the public address only


def test_a_home_feed_that_redirects_outside_keeps_working(net):
    """The poll fetches the typed address twice; the second time must work as well."""
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    net(
        {
            "http://nas.lan/feed": _Resp(302, location="https://example.com/feed"),
            "https://example.com/feed": _Resp(text=_FEED),
        }
    )
    _feed_url, items, _ok, _home = RSSSource.detect("http://nas.lan/feed")
    assert len(items) == 1


def test_a_guessed_path_that_leaves_the_home_does_not_stop_the_next_guess(net):
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    net(
        {
            "http://nas.lan/": _Resp(text="<html>hello</html>"),
            "http://nas.lan/feed": _Resp(302, location="https://example.com/"),
            "https://example.com/": _Resp(text="<html>not a feed</html>"),
            "http://nas.lan/rss": _Resp(text=_FEED),
        }
    )
    feed_url, items, _ok, _home = RSSSource.detect("http://nas.lan/")
    assert feed_url == "http://nas.lan/rss" and len(items) == 1


# --- the connection goes to the address that was checked (LUM-914) -----------


def test_a_name_that_changes_its_answer_is_not_looked_up_again(net, monkeypatch):
    """DNS rebinding: a public answer for the check, link-local for the connection."""
    answers = iter([[_PUBLIC], ["169.254.169.254"]])
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: next(answers))
    requests: list[httpx.Request] = []

    def _handle(request):
        requests.append(request)
        return streamed_response(200, content=b"ok")

    monkeypatch.setattr(
        outbound_signal_fetch, "_feed_transport", lambda: httpx.MockTransport(_handle)
    )
    assert fetch_text("https://rebind.example/x", timeout=5) == "ok"
    (request,) = requests
    assert request.url.host == _PUBLIC
    assert request.headers["host"] == "rebind.example"
    assert request.extensions["sni_hostname"] == "rebind.example"


def test_a_name_that_did_not_resolve_is_not_fetched_by_name(net, monkeypatch):
    def _nxdomain(host):
        raise OSError("no such host")

    seen = net({"https://late.example/": _Resp()})
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", _nxdomain)
    assert fetch_text("https://late.example/", timeout=5) is None
    assert seen == []


def test_the_next_checked_address_is_tried_when_one_refuses(net, monkeypatch):
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda h: ["2606:4700::1", _PUBLIC])
    tried: list[str] = []

    def _handle(request):
        tried.append(request.url.host)
        if len(tried) == 1:
            raise httpx.ConnectError("no IPv6 route")
        return streamed_response(200, content=b"ok")

    monkeypatch.setattr(
        outbound_signal_fetch, "_feed_transport", lambda: httpx.MockTransport(_handle)
    )
    assert fetch_text("https://dual.example/", timeout=5) == "ok"
    assert tried == ["2606:4700::1", _PUBLIC]


def test_the_real_transport_connects_to_the_checked_address(monkeypatch):
    """No mock transport: a real server, reached under a name DNS does not know."""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.headers["Host"].encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "getproxies", dict)
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: ["127.0.0.1"])
    with ThreadingHTTPServer(("127.0.0.1", 0), _Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://feed.invalid:{server.server_port}/"
        try:
            body = fetch_text(url, timeout=5)
        finally:
            server.shutdown()
    assert body == f"feed.invalid:{server.server_port}"


@pytest.mark.parametrize("key", ["https", "all"])
def test_a_proxy_from_the_environment_is_still_used(key, net, monkeypatch):
    net({})
    monkeypatch.setattr(
        outbound_signal_fetch.urllib.request, "getproxies", lambda: {key: "proxy.lan:3128"}
    )
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "proxy_bypass", lambda h: False)
    proxies: list[str] = []
    requests: list[str] = []

    def _handle(request):
        requests.append(str(request.url))
        return streamed_response(200, content=b"ok")

    def _client(proxy):
        proxies.append(proxy)
        return httpx.Client(transport=httpx.MockTransport(_handle))

    monkeypatch.setattr(outbound_signal_fetch, "_proxy_client", _client)
    assert fetch_text("https://example.com/feed", timeout=5) == "ok"
    assert proxies == ["http://proxy.lan:3128"]
    assert requests == ["https://example.com/feed"]


@pytest.mark.parametrize(
    "entry,direct,proxied",
    [
        ("nas.lan:8080", "http://nas.lan:8080/feed", "http://nas.lan:9090/feed"),
        ("nas.lan:80", "http://nas.lan/feed", "http://nas.lan:8080/feed"),
        ("nas.lan", "http://nas.lan:8080/feed", "http://other.lan/feed"),
        ("fd00::5", "http://[fd00::5]/feed", "http://[fd00::6]/feed"),
    ],
)
def test_no_proxy_entries_are_honoured(entry, direct, proxied, monkeypatch):
    monkeypatch.setattr(
        outbound_signal_fetch.urllib.request, "getproxies", lambda: {"http": "http://proxy.lan"}
    )
    monkeypatch.setenv("no_proxy", entry)
    assert outbound_signal_fetch._env_proxy(httpx.URL(direct)) is None
    assert outbound_signal_fetch._env_proxy(httpx.URL(proxied)) == "http://proxy.lan"


def test_the_name_looked_up_is_the_name_the_request_carries(net, monkeypatch):
    seen = net({"http://xn--fa-hia.de/feed": _Resp(text="ok")})
    looked_up: list[str] = []

    def _resolve(host):
        looked_up.append(host)
        return [_PUBLIC]

    monkeypatch.setattr(outbound_http_url, "_resolved_ips", _resolve)
    # The older encoding would look up fass.de, which is somebody else's domain.
    assert fetch_text("http://faß.de/feed", timeout=5) == "ok"
    assert looked_up == ["xn--fa-hia.de"]
    assert seen == ["http://xn--fa-hia.de/feed"]

    # A link saved in a note is read the same way.
    outbound_signal_fetch.fetch_page(
        "http://faß.de/",
        max_bytes=100,
        deadline_seconds=5,
        require_global=True,
        transport=httpx.MockTransport(lambda _r: httpx.Response(404)),
    )
    assert looked_up == ["xn--fa-hia.de"] * 2


# --- what a server answers is data, never another address ---------------------

_FEED = """<?xml version="1.0" encoding="iso-8859-1"?>
<rss version="2.0"><channel><title>Café</title><item><title>Zoë</title></item></channel></rss>"""


def test_a_feed_body_that_is_a_path_or_address_is_not_opened(net, tmp_path, monkeypatch):
    """``feedparser.parse(text)`` would open the file or fetch the address itself."""
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    secret = tmp_path / "secret.xml"
    secret.write_text(_FEED, encoding="iso-8859-1")
    for body in (str(secret), secret.as_uri()):
        net({"https://evil.example/feed": _Resp(text=body)})
        _config, items, _ok, _home = RSSSource.detect("https://evil.example/feed")
        assert items == []


def test_a_malformed_address_from_a_server_is_not_an_error(net, monkeypatch):
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    net(
        {
            "https://ok.example/moved": _Resp(status=302, location="http://[bad"),
            "https://ok.example/page": _feed_link("http://[bad"),
        }
    )
    assert fetch_text("https://ok.example/moved", timeout=5) is None
    _config, items, _ok, _home = RSSSource.detect("https://ok.example/page")
    assert items == []
    page = outbound_signal_fetch.fetch_page(
        "https://ok.example/moved",
        max_bytes=100,
        deadline_seconds=5,
        require_global=True,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(302, headers={"location": "http://[bad"})
        ),
    )
    assert page.error == "unreachable"


def test_a_feed_is_read_in_the_encoding_it_was_decoded_with(net, monkeypatch):
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    net({"https://ok.example/feed": _Resp(text=_FEED)})
    _config, items, _ok, _home = RSSSource.detect("https://ok.example/feed")
    assert [i["title"] for i in items] == ["Zoë"]


# --- adding and polling ------------------------------------------------------


def test_a_guessed_feed_path_that_is_refused_does_not_refuse_the_source(net):
    pytest.importorskip("feedparser")
    from adapters.rss_source import RSSSource

    net(
        {
            "https://blog.example/": _Resp(text="<html>hello</html>"),
            "https://blog.example/feed": _Resp(302, location="http://169.254.169.254/"),
        }
    )
    feed_url, items, reachable, _home = RSSSource.detect("https://blog.example/")
    assert (feed_url, items, reachable) == (None, [], True)


def test_adding_a_site_that_redirects_home_is_refused_with_a_reason(net, monkeypatch):
    """The refusal comes out of detection, after the entry check; it used to be a 500."""
    import main
    from fastapi.testclient import TestClient

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    net({"https://harmless.example/": _Resp(302, location="http://nas.lan/")})
    with TestClient(main.app) as client:
        resp = client.post("/sources", json={"url": "https://harmless.example/", "confirm": False})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "source_url_not_allowed"
    assert "home network" in resp.json()["detail"]["message"]


def test_one_refused_page_does_not_stop_the_pages_after_it(monkeypatch):
    from signals import page_monitor

    import config as _config

    rows = [
        {"id": i, "name": i, "source_type": "page", "url": "http://x.example", "active": True}
        for i in ("first", "second")
    ]
    store = SimpleNamespace(fetch_all=lambda q: rows, fetch_one=lambda q, p: {"at_home": None})
    monkeypatch.setitem(_config._instances, "metadata_store", store)
    checked: list[str] = []

    def _check(source):
        checked.append(source.id)
        raise OutboundURLBlocked("refused")

    monkeypatch.setattr(page_monitor, "_check_page", _check)
    page_monitor._poll_all_pages()
    assert checked == ["first", "second"]


# --- bounded reads (LUM-1139) -------------------------------------------------


def _serve(monkeypatch, handler, *, ips=None):
    """Answer feed requests with ``handler`` at the transport; names resolve to ``ips``."""
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: list(ips or [_PUBLIC]))
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "getproxies", dict)
    monkeypatch.setattr(
        outbound_signal_fetch, "_feed_transport", lambda: httpx.MockTransport(handler)
    )


def test_a_feed_over_the_size_limit_is_not_an_answer(net):
    net(
        {
            "https://big.example/feed": _Resp(text=b"a" * 1025),
            "https://edge.example/feed": _Resp(text=b"a" * 1024),
        }
    )
    assert fetch_text("https://big.example/feed", timeout=5, max_bytes=1024) is None
    assert fetch_text("https://edge.example/feed", timeout=5, max_bytes=1024) == "a" * 1024


def test_a_gzip_feed_is_read_and_a_gzip_bomb_is_not(monkeypatch):
    feed = "<rss>" + "x" * 500 + "</rss>"
    bomb = gzip.compress(b"a" * 200_000)

    def _handle(request):
        payload = gzip.compress(feed.encode()) if request.url.path == "/ok" else bomb
        return streamed_response(200, content=payload, headers={"Content-Encoding": "gzip"})

    _serve(monkeypatch, _handle)
    assert fetch_text("https://gz.example/ok", timeout=5) == feed
    assert len(bomb) < 10_000  # small on the wire, so only the decoded size can refuse it
    assert fetch_text("https://gz.example/bomb", timeout=5, max_bytes=10_000) is None


def test_feeds_ask_only_for_encodings_we_can_read(monkeypatch):
    asked: list[str] = []
    # What httpx asks for on its own depends on the codecs installed (``br`` and ``zstd`` when
    # their libraries are); pretend they are, so a request that leaves it to httpx fails here.
    monkeypatch.setattr(httpx._client, "ACCEPT_ENCODING", "gzip, deflate, br, zstd")

    def _handle(request):
        asked.append(request.headers["accept-encoding"])
        return streamed_response(200, content=b"zzz", headers={"Content-Encoding": "br"})

    _serve(monkeypatch, _handle)
    assert fetch_text("https://br.example/feed", timeout=5) is None
    assert asked == ["gzip, deflate"]


def test_an_empty_feed_is_empty_not_missing(net):
    net({"https://empty.example/feed": _Resp(text=b"")})
    assert fetch_text("https://empty.example/feed", timeout=5) == ""


def test_a_feed_in_latin_1_is_decoded_by_its_charset(monkeypatch):
    bodies = {
        "/latin": ("Zoë".encode("latin-1"), "application/rss+xml; charset=iso-8859-1"),
        "/plain": ("Zoë".encode("utf-8"), "application/rss+xml"),
        "/odd": ("Zoë".encode("utf-8"), "application/rss+xml; charset=nonsense"),
    }

    def _handle(request):
        content, ctype = bodies[request.url.path]
        return streamed_response(200, content=content, headers={"Content-Type": ctype})

    _serve(monkeypatch, _handle)
    for path in bodies:
        assert fetch_text(f"https://cs.example{path}", timeout=5) == "Zoë"


class _SlowHandler(BaseHTTPRequestHandler):
    """Answers one byte every 0.4 s: of the body, or (``headers_slow``) of the status line."""

    headers_slow = False

    def do_GET(self):
        try:
            if self.headers_slow:
                for b in b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok":
                    self.connection.sendall(bytes([b]))
                    time.sleep(0.4)
                return
            self.send_response(200)
            self.send_header("Content-Length", "20")
            self.end_headers()
            for _ in range(20):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.4)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def log_message(self, *args):
        pass


def _slow_read(monkeypatch, *, headers_slow: bool) -> tuple[str | None, float]:
    handler = type("H", (_SlowHandler,), {"headers_slow": headers_slow})
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "getproxies", dict)
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: ["127.0.0.1"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        started = time.monotonic()
        body = fetch_text(
            f"http://slow.invalid:{server.server_port}/", timeout=2, deadline_seconds=1.0
        )
        return body, time.monotonic() - started
    finally:
        server.shutdown()
        server.server_close()


def test_a_dribbling_body_is_cut_off_at_the_deadline(monkeypatch):
    """The documented bound is the deadline plus one read wait (1 + 2 s); unfixed, 8 s."""
    body, elapsed = _slow_read(monkeypatch, headers_slow=False)
    assert body is None
    assert elapsed < 3.0


def test_dribbled_headers_are_cut_off_at_the_deadline(monkeypatch):
    """Only the watchdog can stop this one: no timeout trips on a byte every 0.4 s."""
    body, elapsed = _slow_read(monkeypatch, headers_slow=True)
    assert body is None
    assert elapsed < 3.0


def test_the_deadline_covers_every_hop(monkeypatch):
    requested: list[str] = []

    def _handle(request):
        requested.append(request.url.path)
        time.sleep(0.6)
        if request.url.path == "/first":
            return streamed_response(302, headers={"location": "https://hops.example/second"})
        return streamed_response(200, content=b"done")

    _serve(monkeypatch, _handle)
    assert fetch_text("https://hops.example/first", timeout=5, deadline_seconds=1.0) is None
    # Both hops were asked, so the None is the deadline's, not hop 1 failing.
    assert requested == ["/first", "/second"]
    requested.clear()
    assert fetch_text("https://hops.example/first", timeout=5, deadline_seconds=5.0) == "done"


def test_a_redirect_body_is_not_read(net):
    net(
        {
            "https://r.example/a": _Resp(
                status=302, text=b"x" * 50_000, location="https://r.example/b"
            ),
            "https://r.example/b": _Resp(text="final"),
        }
    )
    assert fetch_text("https://r.example/a", timeout=5, max_bytes=1024) == "final"


def test_a_proxied_feed_is_bounded_too(monkeypatch):
    monkeypatch.setattr(
        outbound_signal_fetch.urllib.request, "getproxies", lambda: {"https": "proxy.lan:3128"}
    )
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "proxy_bypass", lambda h: False)
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: [_PUBLIC])
    size = {"n": 2048}
    used: list[str] = []

    def _client(proxy):
        used.append(proxy)
        return httpx.Client(
            transport=httpx.MockTransport(
                lambda r: streamed_response(200, content=b"p" * size["n"])
            )
        )

    monkeypatch.setattr(outbound_signal_fetch, "_proxy_client", _client)
    assert fetch_text("https://px.example/feed", timeout=5, max_bytes=1024) is None
    size["n"] = 1024
    assert fetch_text("https://px.example/feed", timeout=5, max_bytes=1024) == "p" * 1024
    assert used == ["http://proxy.lan:3128"] * 2  # the proxied path really ran


def test_a_slow_name_lookup_counts_against_the_deadline(monkeypatch):
    requested: list[str] = []

    def _handle(request):
        requested.append(str(request.url))
        return streamed_response(200, content=b"ok")

    _serve(monkeypatch, _handle)

    def _slow(host):
        time.sleep(2)
        return [_PUBLIC]

    monkeypatch.setattr(outbound_http_url, "_resolved_ips", _slow)
    started = time.monotonic()
    assert fetch_text("https://dns.example/feed", timeout=5, deadline_seconds=0.5) is None
    assert time.monotonic() - started < 1.5
    assert requested == []

    # A name that does not resolve at all, with a proxy set: the proxy still serves it.
    def _nxdomain(host):
        raise OSError("no such host")

    monkeypatch.setattr(outbound_http_url, "_resolved_ips", _nxdomain)
    monkeypatch.setattr(
        outbound_signal_fetch.urllib.request, "getproxies", lambda: {"https": "proxy.lan:3128"}
    )
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "proxy_bypass", lambda h: False)
    monkeypatch.setattr(
        outbound_signal_fetch,
        "_proxy_client",
        lambda proxy: httpx.Client(transport=httpx.MockTransport(_handle)),
    )
    assert fetch_text("https://proxy-only.example/feed", timeout=5) == "ok"
    assert requested == ["https://proxy-only.example/feed"]
