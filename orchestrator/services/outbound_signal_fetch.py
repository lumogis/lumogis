# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Validated outbound fetch for the RSS / web-page source class (LUM-838).

Every other source class in this product has an explicit SSRF guard: connectors
get :func:`validate_outbound_connector_base_url`, and IMAP gets
``_validate_imap_host`` plus a Squid ``CONNECT`` tunnel that allowlists mail
hosts by SNI (ADR-174/178). The RSS / web-page class had **none**, at detection
or at poll, and had never been looked at — the other two paths each got a
dedicated decision, this one was simply never on anyone's list.

**This is not a fourth guard.** It reuses the connector validator, which already
encodes the scheme allowlist, the credentials-in-authority rejection, and the
private-IP policy with its env flag and allowlist. What this module adds is the
part the connector path does not need: **following redirects safely**.

## Why redirects needed their own answer

Validating an entry URL while leaving ``follow_redirects=True`` is a partial fix
that reads like a complete one — the first hop is checked and every subsequent
hop is not, so `https://harmless.example/r` → `http://169.254.169.254/` walks
straight past the guard. The two ways out:

* **Disable redirects.** Simplest, and wrong for feeds: `http` → `https`
  upgrades, feed hosts, and moved domains all redirect legitimately, and a feed
  reader that refuses them would break real sources for no security gain.
* **Re-validate every hop.** What this does. Redirects are followed manually, up
  to :data:`_MAX_REDIRECTS`, and each ``Location`` is validated before it is
  fetched.

## The private-address default, decided rather than inherited

``LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS`` defaults to ``true``, and this class
**keeps that shared default** rather than tightening it for itself:

* Watching an internal wiki page or a LAN service's feed is an ordinary thing to
  want in a self-hosted product — the same reasoning that makes
  ``paperless.lan`` the normal case for connectors.
* A per-class divergence would be a fourth policy for a reader to hold in their
  head, and this module exists to avoid exactly that.
* The flag is what an operator sets when they want it off. Before this change it
  did not apply to this class at all; now it does, which is the actual
  improvement.

Any member may add such a source, not only an admin: a household trusts its
members (LUM-914). What is not trusted is the internet. Each saved source carries
a note of whether its address was at home when it was saved, taken from the read
that showed it to the member (LUM-1204). One saved from the internet is read at
public addresses only, whatever its name says later, and once a public address has
answered, no redirect or feed link may lead to the home network. A home address is
tried first, so a name with both kinds counts as home only when its home address
answers. See :func:`fetch_from`.

The delta the original guard closed is therefore **not** "can reach 192.168.x" — that is
deliberate. It is non-``http(s)`` schemes, credentials embedded in the
authority, link-local and metadata addresses when the flag is off, and every
redirect hop that previously bypassed all of it.

## Member links (LUM-1102)

:func:`fetch_page` reads the page behind a link a member saved in a note. A
member's link is not an operator's feed, so the rule is stricter and the read is
connected to the address it checked:

* **Public addresses only** (``require_global``), at every hop, whatever
  ``LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS`` says. The page is stored and shown back
  to the member, so a private address would be a read-back SSRF.
* **Standard web ports only** (80 / 443), so a link cannot reach a published
  service port on the home's own public address or act as a port scan.
* **Connected to the checked address** (``Host`` header and TLS SNI keep the
  hostname), so a second lookup cannot answer differently (rebinding).
* ``trust_env=False``: link reads ignore ``HTTP(S)_PROXY``. An install that
  reaches the internet only through a proxy reads no links (``unreachable``).
* A caller may stop the read at a redirect (``stop_at``): that target is not asked for.
* No cookies, no referrer, a bounded body, a wall-clock deadline for the whole
  read, and no URL, host or page text in any log line.

## Feeds and watched pages (LUM-1139)

:func:`fetch_from` is bounded the same way (size and a whole-call deadline, name
lookups included), but keeps what makes a feed different from a member link: proxies
and home sources are allowed, and any content type is read.

* The deadline can be overshot by at most one per-wait ``timeout``. Closing the client
  does not wake a socket read that is already blocked; it ends at its next byte or its
  read timeout. Feeds keep the caller's ``timeout`` as the read wait, not
  :data:`READ_SLICE_SECONDS`, because a slow feed server may take longer than 3 s to
  send its first byte.
* The bound holds for a dribbled status line too: ``client.close()`` closes the
  socket, so the read that is blocked ends at its next byte or its read wait, and the
  next read on the closed socket fails at once (Python sets the socket's descriptor to
  -1). h11 reads headers through those same reads, so there is no unbounded loop.
* The only encodings read are identity, gzip and deflate, and the request asks for no
  others. A server that ignores ``Accept-Encoding`` and sends ``br`` or ``zstd`` now
  counts as "did not answer", where httpx used to decode it when the library was
  installed. That is deliberate: the bounded read cannot cap what it cannot decompress.
"""

from __future__ import annotations

import codecs
import ipaddress
import logging
import threading
import time
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin
from urllib.parse import urlparse

import httpx
from __version__ import __version__
from services.outbound_http_url import OutboundHostUnresolved
from services.outbound_http_url import OutboundResolveDeadline
from services.outbound_http_url import bounded_resolver
from services.outbound_http_url import validate_outbound_connector_base_url

from services import outbound_http_url

_log = logging.getLogger(__name__)

# Enough for the ordinary http→https and domain-move chains, far short of a
# redirect loop. httpx's own default is 20.
_MAX_REDIRECTS = 5


class OutboundURLBlocked(ValueError):
    """The URL is refused by outbound policy — distinct from "it did not answer".

    A caller must be able to tell these apart. A blocked URL is a decision the
    product made and can explain; an unreachable one is a fact about the world.
    Collapsing them is how a refused source ends up reported as "no feed found",
    which tells the user nothing they can act on.
    """


class LeadsHome(OutboundURLBlocked):
    """A site on the internet leads to the home network."""


def _on_the_internet(ip: str) -> bool:
    """Whether ``ip`` is a public address, by the rule for links in notes."""
    return (
        outbound_http_url._ip_policy_violation(
            ipaddress.ip_address(ip),
            hostname="",
            allow_private=False,
            allowlist=frozenset(),
            require_global=True,
        )
        is None
    )


def _unspecified(ip: str) -> bool:
    """``0.0.0.0`` or ``::``, which is how a DNS filter blocks a name."""
    return ipaddress.ip_address(ip).is_unspecified


def _home_address(ip: str) -> bool:
    return not _on_the_internet(ip) and not _unspecified(ip)


def _refuse_home(refused: list[str]) -> OutboundURLBlocked:
    """The refusal of ``refused`` addresses; a DNS filter's answer leads nowhere."""
    kind = OutboundURLBlocked if all(map(_unspecified, refused)) else LeadsHome
    return kind("a site on the internet may not lead Lumogis to an address on the home network")


def _may_ask(url: str, ips: list[str]) -> list[str]:
    """The addresses of ``url`` that a source from the internet may be asked at.

    Behind a proxy, which picks the address itself, any home address refuses the name.
    """
    home = [ip for ip in ips if not _on_the_internet(ip)]
    if not home:
        return ips
    public = [ip for ip in ips if ip not in home]
    if not public or _env_proxy(httpx.URL(url)):
        raise _refuse_home(home)
    return public


def _resolver_for(url: str, lookup: Callable[[str], list[str]] | None = None):
    """Look up the name httpx will send, which for a few letters is another domain.

    The validator encodes international names the older way (``faß.de`` becomes
    ``fass.de``), httpx the current way. Pinning needs both to mean one server.
    """

    def _resolve(idna_host: str) -> list[str]:
        host = urlparse(url).hostname or ""
        if not host.isascii():
            try:
                idna_host = httpx.URL(scheme="http", host=host).raw_host.decode("ascii")
            except httpx.InvalidURL as exc:
                raise ValueError("URL hostname is not a valid IDNA hostname") from exc
        return (lookup or outbound_http_url._resolved_ips)(idna_host)

    return _resolve


def validate_signal_source_url(url: str, *, deadline: float | None = None) -> list[str]:
    """Raise :class:`OutboundURLBlocked` if `url` must not be fetched.

    Returns the addresses that were checked; empty when the name did not resolve.
    With a ``deadline`` (a ``time.monotonic()`` stamp) the name lookup is bounded by it,
    and one that is still running at the deadline counts as a name that did not resolve.
    """
    lookup = bounded_resolver(deadline) if deadline is not None else None
    try:
        return validate_outbound_connector_base_url(
            url, resolve_host=_resolver_for(url, lookup=lookup)
        )
    except OutboundResolveDeadline:
        # The lookup's worker thread is left to finish on its own, as in ``fetch_page``.
        # At most one per ``fetch_from`` call: the deadline is spent after it.
        _log.debug("signal_fetch_dns_deadline")
        return []
    except ValueError as exc:
        raise OutboundURLBlocked(str(exc)) from exc


def leads_to_the_internet(url: str, *, deadline: float) -> bool:
    """Whether ``url`` names a server outside the home; False when that is not known."""
    try:
        return any(map(_on_the_internet, validate_signal_source_url(url, deadline=deadline)))
    except OutboundURLBlocked:
        return False


def _env_proxy(url: httpx.URL) -> str | None:
    """The proxy the environment names for ``url`` (``HTTP(S)_PROXY``, ``ALL_PROXY``)."""
    proxies = urllib.request.getproxies()
    proxy = proxies.get(url.scheme) or proxies.get("all")
    # ``NO_PROXY`` names a host, or a host with its port (the default one included).
    port = url.port or (443 if url.scheme == "https" else 80)
    if not proxy or any(
        urllib.request.proxy_bypass(name) for name in (url.host, f"{url.host}:{port}")
    ):
        return None
    return proxy if "://" in proxy else f"http://{proxy}"


def _feed_transport() -> httpx.BaseTransport:
    """Direct transport for feeds and pages. A function so tests can replace it.

    ``trust_env`` here only honours ``SSL_CERT_FILE`` / ``SSL_CERT_DIR``, which a
    home with its own certificate authority sets; a transport never reads proxies.
    """
    return httpx.HTTPTransport(trust_env=True, limits=httpx.Limits(max_keepalive_connections=0))


#: Feeds and watched pages (LUM-1139): decoded bytes one read may hold. Podcast feeds
#: with full show notes reach several MB; more than this is not a feed.
FEED_MAX_BYTES = 10 * 1024 * 1024
#: Wall-clock limit for one ``fetch_from`` call, every hop included. ``timeout``
#: stays the limit for each socket wait.
FEED_DEADLINE_SECONDS = 30.0
_FEED_HEADERS = {"Accept-Encoding": "gzip, deflate"}  # what _decode_body can read


@dataclass(frozen=True)
class _Hop:
    """What one feed hop answered: a redirect (``location``), a status, or a 200 body."""

    status: int
    location: str | None
    text: str | None
    too_large: bool = False
    #: The address that answered is not a public one.
    home: bool = False


@dataclass(frozen=True)
class Fetched:
    """What one read got: ``text`` of a 200 answer, else why there is none.

    ``status`` is 0 when nothing answered; a 200 whose body could not be read has no text.
    ``from_home`` says every hop was on the home network.
    ``first_home`` says so of the address as given: a home address answered it or, when
    nothing did, its name gave home addresses only.
    """

    text: str | None
    status: int
    from_home: bool
    too_large: bool = False
    first_home: bool = False


def _proxy_client(proxy: str) -> httpx.Client:
    """Client that reaches the world through ``proxy``. A function so tests can replace it.

    ``trust_env`` stays on, as it was for ``httpx.get``: it honours ``SSL_CERT_FILE``, and
    the explicit ``proxy`` wins over the environment's proxies.
    """
    return httpx.Client(
        proxy=proxy,
        follow_redirects=False,
        limits=httpx.Limits(max_keepalive_connections=0),
    )


# Not encodings of a page or a file, but Python would decode them, and some take for ever
# on a long body. The server names the encoding.
_NOT_A_CHARSET = {"punycode", "idna", "unicode-escape", "raw-unicode-escape", "undefined"}


def _charset(resp: httpx.Response) -> str:
    # ``resp.encoding`` is already UTF-8 for a name Python doesn't know.
    name = resp.encoding or "utf-8"
    return "utf-8" if codecs.lookup(name).name in _NOT_A_CHARSET else name


def _read_checked(
    current: str, ips: list[str], *, timeout: float, deadline: float, max_bytes: int
) -> _Hop | None:
    """GET ``current`` from one of the addresses that were checked, or ``None``.

    A second lookup could answer differently from the one the policy judged
    (DNS rebinding), so the name is never looked up again. The body is read through
    :func:`_decode_body`, so it never exceeds ``max_bytes``; a watchdog closes the
    client at ``deadline``. ``None`` means nothing answered. Once a 200 has answered, a
    body that cannot be read is a :class:`_Hop` without text, so the caller knows which
    address answered.
    """
    url = httpx.URL(current)
    if proxy := _env_proxy(url):
        # The proxy resolves the name itself; there is no address here to hold it to.
        # Named explicitly, so httpx cannot decide to go direct after all.
        client = _proxy_client(proxy)
        targets: list[tuple[str, dict[str, str], dict]] = [(current, {}, {})]
        # No address is known to have answered: home only if the name has nothing else.
        homes = [bool(ips) and not any(_on_the_internet(ip) for ip in ips)]
    else:
        # An unresolved name was never checked, so it is not fetched by name either.
        candidates = ips[:MAX_ADDRESSES_TRIED]
        if not candidates:
            return None
        # Home addresses come first; one place stays for a public one.
        public = [ip for ip in ips[MAX_ADDRESSES_TRIED:] if _on_the_internet(ip)]
        if public and not any(map(_on_the_internet, candidates)):
            candidates[-1] = public[0]
        client = httpx.Client(transport=_feed_transport(), trust_env=False)
        targets = [_pinned(url, ip) for ip in candidates]
        homes = [not _on_the_internet(ip) for ip in candidates]
    left = deadline - time.monotonic()
    if left <= 0:
        client.close()
        return None
    # One connect allowance shared by all addresses, so a dead host takes no longer.
    limits = httpx.Timeout(min(timeout, left), connect=min(timeout / len(targets), left))
    # The timeouts bound each socket wait, not the whole read; the watchdog does.
    watchdog = threading.Timer(left, client.close)
    watchdog.daemon = True
    watchdog.start()
    try:
        with client:
            for (target, host_header, extensions), home in zip(targets, homes, strict=True):
                try:
                    with client.stream(
                        "GET",
                        target,
                        headers=_FEED_HEADERS | host_header,
                        extensions=extensions,
                        timeout=limits,
                    ) as resp:
                        if resp.is_redirect:
                            # The body of a redirect is never read.
                            location = resp.headers.get("location")
                            return _Hop(resp.status_code, location, None, home=home)
                        if resp.status_code != 200:
                            return _Hop(resp.status_code, None, None, home=home)
                        try:
                            body = _decode_body(resp, max_bytes=max_bytes, deadline=deadline)
                            if isinstance(body, str):
                                _log.debug("signal_fetch_bounded error=%s", body)
                                too_large = body == "too_large"
                                return _Hop(200, None, None, too_large=too_large, home=home)
                            text = body.decode(_charset(resp), errors="replace")
                        except Exception as exc:
                            # Also the RuntimeError of a client the watchdog has closed.
                            _log.debug("signal_fetch_bounded error=%s", type(exc).__name__)
                            return _Hop(200, None, None, home=home)
                        return _Hop(200, None, text, home=home)
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    continue
    finally:
        watchdog.cancel()
    return None


def fetch_from(
    url: str,
    *,
    timeout: float,
    allow_home: bool,
    max_bytes: int = FEED_MAX_BYTES,
    deadline_seconds: float = FEED_DEADLINE_SECONDS,
) -> Fetched:
    """Fetch `url` with outbound policy applied to **every** hop.

    The :class:`Fetched` text is ``None`` when the host did not answer usefully (non-2xx,
    connection error,
    timeout, too many redirects), and also when the body is longer than ``max_bytes``
    (decoded) or the whole call, every hop and name lookup included, ran past
    ``deadline_seconds``. ``timeout`` stays the limit for each socket wait.

    ``allow_home=False`` is for an address saved from the internet, or named by a site
    on the internet: only its public addresses are asked, and :class:`LeadsHome` is
    raised when it has none. A redirect from the internet is held to the same rule.

    Raises :class:`OutboundURLBlocked` when the URL — or any redirect target —
    is refused by policy. A blocked redirect raises rather than returning
    ``None`` on purpose: it is a policy event worth surfacing, not a network
    fact, and silently treating it as "unreachable" would hide the one case this
    module exists to catch.
    """
    return _fetch(
        url,
        timeout=timeout,
        allow_home=allow_home,
        max_bytes=max_bytes,
        deadline_seconds=deadline_seconds,
    )


def fetch_private(url: str, *, timeout: float = 30.0, allow_home: bool) -> Fetched:
    """:func:`fetch_from` for an address that is itself a secret, such as a private link.

    Log lines name the host only and the type of an error only, and
    :class:`OutboundURLBlocked` (or :class:`LeadsHome`) carries no address.
    """
    try:
        return _fetch(
            url,
            timeout=timeout,
            allow_home=allow_home,
            max_bytes=FEED_MAX_BYTES,
            deadline_seconds=FEED_DEADLINE_SECONDS,
            private=True,
        )
    except OutboundURLBlocked as exc:
        raise type(exc)("the address is refused by outbound policy") from None


def _fetch(
    url: str,
    *,
    timeout: float,
    allow_home: bool,
    max_bytes: int,
    deadline_seconds: float,
    private: bool = False,
) -> Fetched:
    """The loop behind :func:`fetch_from`. ``private`` keeps the address out of the log."""

    def at(address: str) -> str:
        if not private:
            return f"url={address}"
        try:
            return f"host={urlparse(address).hostname}"
        except ValueError:
            return "host=?"

    deadline = time.monotonic() + deadline_seconds
    current = url
    status = 0
    first_home: bool | None = None

    def nothing(*, too_large: bool = False) -> Fetched:
        home = bool(first_home)
        return Fetched(None, status, allow_home and home, too_large, home)

    for redirects in range(_MAX_REDIRECTS + 1):
        ips = validate_signal_source_url(current, deadline=deadline)
        if first_home is None:
            # Stands until the first hop is answered.
            first_home = bool(ips) and all(map(_home_address, ips))
        try:
            if allow_home:
                # Home first: some home routers give a device a private and a public
                # address, and the one that answers says where the source is.
                ips = sorted(ips, key=_on_the_internet)
            else:
                ips = _may_ask(current, ips)
            hop = _read_checked(
                current, ips, timeout=timeout, deadline=deadline, max_bytes=max_bytes
            )
        except OutboundURLBlocked:
            raise
        except Exception as exc:
            # Includes the RuntimeError httpx raises on a client the watchdog has closed.
            why = type(exc).__name__ if private else exc
            _log.debug("signal_fetch_failed %s err=%s", at(current), why)
            return nothing()
        if hop is None:
            _log.debug("signal_fetch_unreachable %s", at(current))
            return nothing()
        status = hop.status
        if redirects == 0:
            first_home = hop.home
        allow_home = allow_home and hop.home

        if hop.location is not None:
            if not hop.location:
                _log.debug("signal_fetch_redirect_without_location %s", at(current))
                return nothing()
            # Relative Locations are legal and common; resolve against the hop
            # we actually fetched, then validate the result — the validator
            # needs an absolute URL to have a host to check.
            try:
                current = urljoin(current, hop.location)
            except ValueError:  # a malformed address, such as ``http://[bad``
                _log.debug("signal_fetch_bad_redirect %s", at(current))
                return nothing()
            continue

        if hop.status != 200:
            _log.debug("signal_fetch_status %s status=%s", at(current), hop.status)
            return nothing()
        if time.monotonic() > deadline:
            return nothing()
        return Fetched(hop.text, status, allow_home, hop.too_large, bool(first_home))

    _log.info("signal_fetch_too_many_redirects %s", at(url))
    return nothing()


# ─── Member links (LUM-1102) ────────────────────────────────────────────────

#: The longest any one socket read may wait, so the deadline overshoots by at
#: most one slice.
READ_SLICE_SECONDS = 3.0
#: Checked addresses tried per hop (the validator still checks all of them).
MAX_ADDRESSES_TRIED = 3
_CONNECT_SECONDS = 3.0
_DNS_SECONDS = 5.0
_PAGE_HEADERS_KEPT = ("content-type", "cf-mitigated", "server")
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_REDIRECT_CODES = (301, 302, 303, 307, 308)
USER_AGENT = f"Mozilla/5.0 (compatible; Lumogis/{__version__}; +https://github.com/lumogis/lumogis)"

PageFetchError = Literal["unreachable", "too_large", "not_a_page", "private_link"]


@dataclass(frozen=True)
class PageFetch:
    """What one member-link read got back.

    ``headers`` keeps only ``content-type``, ``cf-mitigated`` and ``server``
    (lower-cased keys). ``error`` is set when there is no usable body.
    """

    status: int
    final_url: str
    headers: dict[str, str]
    body: bytes
    error: PageFetchError | None = None


def _failed(error: PageFetchError, current: str = "", status: int = 0) -> PageFetch:
    return PageFetch(status=status, final_url=current, headers={}, body=b"", error=error)


def _pinned(url: httpx.URL, ip: str) -> tuple[str, dict[str, str], dict]:
    """URL, ``Host`` header and extensions that send a request for ``url`` to ``ip``.

    The hostname (IDNA form) stays what the server and the certificate check see.
    """
    extensions: dict = {}
    if url.scheme == "https":
        extensions["sni_hostname"] = url.raw_host.decode("ascii")
    return str(url.copy_with(host=ip)), {"Host": url.netloc.decode("ascii")}, extensions


def _request_target(current: str, ip: str | None) -> tuple[str, dict[str, str], dict]:
    """URL, headers and extensions for one request to one checked address."""
    parsed = httpx.URL(current)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Encoding": "gzip, deflate",
    }
    if ip is None:
        return str(parsed), headers, {}
    target, host_header, extensions = _pinned(parsed, ip)
    return target, headers | host_header, extensions


def _decode_body(
    resp: httpx.Response, *, max_bytes: int, deadline: float
) -> bytes | PageFetchError:
    """Read the streamed body, decoded, never holding more than ``max_bytes + 1``."""
    encoding = (resp.headers.get("content-encoding") or "identity").strip().lower()
    if encoding not in ("", "identity", "gzip", "deflate"):
        return "not_a_page"
    decoder = zlib.decompressobj(47) if encoding in ("gzip", "deflate") else None
    retried = False
    fed = bytearray()  # raw bytes fed so far, replayed if a raw-deflate retry is needed
    out = bytearray()
    raw_total = 0
    for chunk in resp.iter_raw():
        if time.monotonic() > deadline:
            return "unreachable"
        raw_total += len(chunk)
        if raw_total > max_bytes:
            return "too_large"
        if decoder is None:
            out += chunk
            if len(out) > max_bytes:
                return "too_large"
            continue
        data = chunk
        if encoding == "deflate" and not retried:
            fed += chunk
        while True:
            room = max_bytes + 1 - len(out)
            try:
                got = decoder.decompress(data, room)
            except zlib.error:
                if encoding == "deflate" and not retried and not out:
                    # Raw deflate (no zlib header): replay everything fed so far, once.
                    retried = True
                    decoder = zlib.decompressobj(-15)
                    data = bytes(fed)
                    continue
                return "not_a_page"
            out += got
            if len(out) > max_bytes:
                return "too_large"
            data = decoder.unconsumed_tail
            if not data and len(got) < room:
                break
    return bytes(out)


def fetch_page(
    url: str,
    *,
    max_bytes: int,
    deadline_seconds: float,
    require_global: bool,
    stop_at: Callable[[str], bool] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> PageFetch:
    """Read one page for a member link (see "Member links" in the module docstring).

    Raises :class:`OutboundURLBlocked` when the URL, or any redirect target, is
    refused by policy. Everything else that goes wrong is a ``PageFetch`` with an
    ``error``: a name that does not resolve, a slow lookup, a connection error, a
    redirect loop and the deadline are all ``unreachable`` (never a refusal), a
    decoded body over ``max_bytes`` is ``too_large``, a non-HTML page is
    ``not_a_page``. Logs the hop count and an error code only.

    ``stop_at`` is asked about every redirect target (the absolute address, not ``url``
    itself) before anything is looked up or sent for it; true ends the read as
    ``private_link``.
    """
    deadline = time.monotonic() + deadline_seconds
    current = url
    hops = 0
    result = _failed("unreachable")
    # No keep-alive: every hop opens its own connection, so a redirect to another name on
    # the same address gets its own TLS handshake and certificate check for that name.
    client = httpx.Client(
        transport=transport,
        trust_env=False,
        follow_redirects=False,
        limits=httpx.Limits(max_keepalive_connections=0),
    )
    # The per-request timeouts bound each socket operation, not the whole request: a server
    # that dribbles its handshake or headers one byte per slice never trips them. The
    # watchdog closes the client at the deadline, so the blocked read fails within one more
    # byte or one read slice, whatever the server's pace.
    watchdog = threading.Timer(max(deadline_seconds, 0.0), client.close)
    watchdog.daemon = True
    watchdog.start()
    try:
        with client:
            for hops in range(_MAX_REDIRECTS + 1):
                client.cookies.clear()
                result = _fetch_hop(
                    client,
                    current,
                    max_bytes=max_bytes,
                    deadline=deadline,
                    require_global=require_global,
                )
                if isinstance(result, str):
                    if stop_at is not None and stop_at(result):
                        result = _failed("private_link")
                        break
                    current = result
                    continue
                break
            else:
                result = _failed("unreachable")
    except (httpx.HTTPError, httpx.InvalidURL, OSError, RuntimeError):
        # RuntimeError: httpx refuses a request on a client the watchdog has closed.
        result = _failed("unreachable")
    finally:
        watchdog.cancel()
    if time.monotonic() > deadline and result.error is None:
        result = _failed("unreachable")
    _log.info("page_fetch hops=%d error=%s", hops + 1, result.error)
    return result


def _fetch_hop(
    client: httpx.Client,
    current: str,
    *,
    max_bytes: int,
    deadline: float,
    require_global: bool,
) -> PageFetch | str:
    """One hop: the next URL (a redirect), or the final :class:`PageFetch`."""
    if deadline - time.monotonic() <= 0:
        return _failed("unreachable")
    try:
        ips = validate_outbound_connector_base_url(
            current,
            require_global=require_global,
            resolve_host=_resolver_for(
                current, bounded_resolver(min(deadline, time.monotonic() + _DNS_SECONDS))
            ),
        )
    except (OutboundHostUnresolved, OutboundResolveDeadline):
        return _failed("unreachable")
    except ValueError as exc:
        raise OutboundURLBlocked(str(exc)) from exc

    for ip in list(ips[:MAX_ADDRESSES_TRIED]) or [None]:
        left = deadline - time.monotonic()
        if left <= 0:
            return _failed("unreachable")
        target, headers, extensions = _request_target(current, ip)
        timeout = httpx.Timeout(
            connect=min(_CONNECT_SECONDS, left),
            read=min(READ_SLICE_SECONDS, left),
            write=min(_CONNECT_SECONDS, left),
            pool=min(_CONNECT_SECONDS, left),
        )
        try:
            with client.stream(
                "GET", target, headers=headers, extensions=extensions, timeout=timeout
            ) as resp:
                return _handle_response(resp, current, max_bytes=max_bytes, deadline=deadline)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            continue
    return _failed("unreachable")


def _handle_response(
    resp: httpx.Response, current: str, *, max_bytes: int, deadline: float
) -> PageFetch | str:
    status = resp.status_code
    if status in _REDIRECT_CODES:
        location = resp.headers.get("location")
        if not location:
            return _failed("unreachable", current, status)
        # Relative Locations resolve against the hostname URL, never the IP one.
        try:
            return urljoin(current, location)
        except ValueError:  # a malformed address, such as ``http://[bad``
            return _failed("unreachable", current, status)

    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    kept = {k: resp.headers[k] for k in _PAGE_HEADERS_KEPT if k in resp.headers}
    is_html = ctype in _HTML_TYPES
    if 200 <= status < 300 and not is_html:
        return PageFetch(status, current, kept, b"", "not_a_page")
    if not is_html:
        # A non-2xx answer that is not a page: the status alone says what it was.
        return PageFetch(status, current, kept, b"", None)
    body = _decode_body(resp, max_bytes=max_bytes, deadline=deadline)
    if isinstance(body, str):
        return PageFetch(status, current, kept, b"", body)
    return PageFetch(status, current, kept, body, None)
