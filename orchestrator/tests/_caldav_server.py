# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A small CalDAV server on localhost, so tests run the real ``caldav`` library.

LUM-1132 went unnoticed because every test handed the adapter a made-up event
object. Here the library makes real requests and parses real iCalendar text.
"""

import threading
from base64 import b64encode
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from textwrap import dedent
from xml.sax.saxutils import escape

_PRINCIPAL = (
    "<d:resourcetype><d:collection/><d:principal/></d:resourcetype>"
    "<d:current-user-principal><d:href>/me/</d:href></d:current-user-principal>"
    "<c:calendar-home-set><d:href>/me/</d:href></c:calendar-home-set>"
)
_CALENDAR = (
    "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
    "<d:displayname>Calendar</d:displayname>"
    '<c:supported-calendar-component-set><c:comp name="VEVENT"/>'
    "</c:supported-calendar-component-set>"
)


def ics(body: str) -> str:
    """Wrap one or more VEVENT bodies (separated by ``---``) in a calendar object."""
    events = "".join(
        f"BEGIN:VEVENT\nDTSTAMP:20260101T000000Z\n{dedent(part).strip()}\nEND:VEVENT\n"
        for part in body.split("---")
    )
    text = f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n{events}END:VCALENDAR\n"
    return text.replace("\n", "\r\n")


class FakeCalDAV:
    """``calendars[path][object path]`` is iCalendar text. The server does not filter by
    time, which the standard allows a client to see: the adapter applies the window."""

    def __init__(self) -> None:
        self.calendars: dict[str, dict[str, str]] = {"/me/home/": {}}
        self.status: dict[str, int] = {}  # path -> answer with this error instead
        self.requests: list[tuple[str, str]] = []
        self.login: tuple[str, str] | None = None  # set: only this login gets an answer
        self.url = ""

    @property
    def home(self) -> dict[str, str]:
        return self.calendars["/me/home/"]

    def put(self, name: str, body: str) -> None:
        self.home[f"/me/home/{name}.ics"] = ics(body)

    def remove(self, name: str) -> None:
        del self.home[f"/me/home/{name}.ics"]

    def opens(self, authorization: str | None) -> bool:
        if self.login is None:
            return True
        return authorization == "Basic " + b64encode(":".join(self.login).encode()).decode()

    def answer(self, method: str, path: str) -> tuple[int, str, str]:
        self.requests.append((method, path))
        if path in self.status:
            return self.status[path], "text/plain", "no"
        if method == "PROPFIND":
            items = {path: _CALENDAR if path in self.calendars else _PRINCIPAL}
            if path == "/me/":
                items |= {calendar: _CALENDAR for calendar in self.calendars}
            return 207, "application/xml", _multistatus(items)
        if method == "REPORT":
            items = {
                href: f"<d:getetag>1</d:getetag><c:calendar-data>{escape(text)}</c:calendar-data>"
                for href, text in self.calendars.get(path, {}).items()
            }
            return 207, "application/xml", _multistatus(items)
        for objects in self.calendars.values():
            if path in objects:
                return 200, "text/calendar; charset=utf-8", objects[path]
        return 404, "text/plain", "not here"


def _multistatus(items: dict[str, str]) -> str:
    responses = "".join(
        f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{prop}</d:prop>"
        "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        for href, prop in items.items()
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:" '
        f'xmlns:c="urn:ietf:params:xml:ns:caldav">{responses}</d:multistatus>'
    )


@contextmanager
def running():
    fake = FakeCalDAV()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _reply(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if fake.opens(self.headers.get("Authorization")):
                status, kind, text = fake.answer(self.command, self.path)
            else:
                status, kind, text = 401, "text/plain", "no"
            body = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            if status == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="test"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("DAV", "1, calendar-access")
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_PROPFIND = do_REPORT = do_OPTIONS = _reply

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    fake.url = f"http://127.0.0.1:{server.server_port}/"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
