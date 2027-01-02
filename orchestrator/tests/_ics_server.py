# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A small web server on localhost that serves ``.ics`` files, for private calendar links."""

import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

# Stands in for the long random part of a private link.
SECRET = "s3cret-9f31c2aa77"
PATH = f"/calendar/ical/{SECRET}/basic.ics"


class FakeICS:
    """``files[path]`` is what a GET answers with status 200."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.status: dict[str, int] = {}  # path -> answer with this status instead
        self.location: dict[str, str] = {}  # path -> 302 to this address
        self.requests: list[str] = []
        self.port = 0
        self.url = ""

    @property
    def link(self) -> str:
        return f"{self.url}{PATH}"

    def publish(self, text: str, path: str = PATH) -> None:
        self.files[path] = text


@contextmanager
def running():
    fake = FakeICS()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            fake.requests.append(self.path)
            headers = {"Content-Type": "text/calendar; charset=utf-8"}
            if self.path in fake.location:
                status, body = 302, b""
                headers["Location"] = fake.location[self.path]
            elif self.path in fake.status:
                status, body = fake.status[self.path], b"no"
            elif self.path in fake.files:
                status, body = 200, fake.files[self.path].encode()
            else:
                status, body = 404, b"not here"
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.handle_error = lambda *args: None  # a client that stops reading early
    fake.port = server.server_port
    fake.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
